"""LLM Token 用量持久化与聚合统计。"""

from __future__ import annotations

import sqlite3
from datetime import tzinfo

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.base.time import utc_now
from syvrio.backend.infra.observability.diagnostics import record_event
from syvrio.backend.infra.persistence import usage_schema
from syvrio.backend.infra.persistence.database import database_path, transaction

_VALID_RANGES = frozenset({"today", "month", "all"})


def _calendar_day(day: str | None, zone: tzinfo | None) -> str:
    """按指定时区（省略时为本机时区）取日历日；显式传入 day 时优先使用。"""
    return day or utc_now().astimezone(zone).date().isoformat()


def _empty_summary(range_name: str) -> dict:
    return {
        "range": range_name,
        "total": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "requests": 0,
        },
        "by_provider": [],
        "by_model": [],
        "by_source": [],
    }


def record_llm_usage(
    paths: SyvrioPaths,
    *,
    provider: str,
    model: str,
    source: str,
    prompt_tokens: int,
    completion_tokens: int,
    requests: int = 1,
    day: str | None = None,
    zone: tzinfo | None = None,
) -> None:
    """按日期、供应商、模型和来源累加一次 LLM 调用的 Token 用量。

    provider 未返回 usage 时输入输出都是 0：跳过落盘，避免虚增请求次数并拉低均值。
    """
    if not database_path(paths).exists():
        return
    prompt = max(0, int(prompt_tokens or 0))
    completion = max(0, int(completion_tokens or 0))
    if prompt <= 0 and completion <= 0:
        return
    day_value = _calendar_day(day, zone)
    total = prompt + completion
    reqs = max(1, int(requests or 1))
    provider_name = (provider or "unknown").strip() or "unknown"
    model_name = (model or "unknown").strip() or "unknown"
    source_name = (source or "other").strip() or "other"
    try:
        with transaction(paths) as db:
            usage_schema.install(db)
            db.execute(
                """INSERT INTO llm_usage(
                    date, provider, model, source,
                    prompt_tokens, completion_tokens, total_tokens, requests
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date, provider, model, source) DO UPDATE SET
                    prompt_tokens = prompt_tokens + excluded.prompt_tokens,
                    completion_tokens = completion_tokens + excluded.completion_tokens,
                    total_tokens = total_tokens + excluded.total_tokens,
                    requests = requests + excluded.requests""",
                (
                    day_value,
                    provider_name,
                    model_name,
                    source_name,
                    prompt,
                    completion,
                    total,
                    reqs,
                ),
            )
    except (OSError, ValueError, sqlite3.Error) as exc:
        record_event("degraded.llm_usage", exc)


def summarize_llm_usage(
    paths: SyvrioPaths,
    *,
    range_name: str = "month",
    today: str | None = None,
    zone: tzinfo | None = None,
) -> dict:
    """返回指定时间范围内的总计、按供应商、按模型和按来源聚合的 Token 统计。"""
    if range_name not in _VALID_RANGES:
        raise ValueError("Unsupported usage range.")
    if not database_path(paths).exists():
        return _empty_summary(range_name)
    today_value = _calendar_day(today, zone)
    where = ""
    params: tuple[str, ...] = ()
    if range_name == "today":
        where = "WHERE date = ?"
        params = (today_value,)
    elif range_name == "month":
        where = "WHERE date LIKE ?"
        params = (f"{today_value[:7]}-%",)
    try:
        with transaction(paths, write=False) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (usage_schema.LLM_USAGE_TABLE,),
            ).fetchone()
            if not exists:
                return _empty_summary(range_name)
            total_row = db.execute(
                f"""SELECT
                    COALESCE(SUM(prompt_tokens), 0),
                    COALESCE(SUM(completion_tokens), 0),
                    COALESCE(SUM(total_tokens), 0),
                    COALESCE(SUM(requests), 0)
                FROM llm_usage {where}""",
                params,
            ).fetchone()
            provider_rows = db.execute(
                f"""SELECT
                    provider,
                    COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                    COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    COALESCE(SUM(requests), 0) AS requests
                FROM llm_usage {where}
                GROUP BY provider
                ORDER BY total_tokens DESC, requests DESC""",
                params,
            ).fetchall()
            model_rows = db.execute(
                f"""SELECT
                    provider,
                    model,
                    COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                    COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    COALESCE(SUM(requests), 0) AS requests
                FROM llm_usage {where}
                GROUP BY provider, model
                ORDER BY total_tokens DESC, requests DESC""",
                params,
            ).fetchall()
            source_rows = db.execute(
                f"""SELECT
                    source,
                    COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                    COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    COALESCE(SUM(requests), 0) AS requests
                FROM llm_usage {where}
                GROUP BY source
                ORDER BY total_tokens DESC, requests DESC""",
                params,
            ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return _empty_summary(range_name)
        raise
    return {
        "range": range_name,
        "total": {
            "prompt_tokens": int(total_row[0]),
            "completion_tokens": int(total_row[1]),
            "total_tokens": int(total_row[2]),
            "requests": int(total_row[3]),
        },
        "by_provider": [
            {
                "provider": row[0],
                "prompt_tokens": int(row[1]),
                "completion_tokens": int(row[2]),
                "total_tokens": int(row[3]),
                "requests": int(row[4]),
            }
            for row in provider_rows
        ],
        "by_model": [
            {
                "provider": row[0],
                "model": row[1],
                "prompt_tokens": int(row[2]),
                "completion_tokens": int(row[3]),
                "total_tokens": int(row[4]),
                "requests": int(row[5]),
            }
            for row in model_rows
        ],
        "by_source": [
            {
                "source": row[0],
                "prompt_tokens": int(row[1]),
                "completion_tokens": int(row[2]),
                "total_tokens": int(row[3]),
                "requests": int(row[4]),
            }
            for row in source_rows
        ],
    }
