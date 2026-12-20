"""云端供应商的本机实耗：按供应商、用途和月份累计真实发出的上游请求数。"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.observability.diagnostics import record_once
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.infra.persistence.usage_schema import install


def usage_month(stamp: float) -> str:
    """按本机时区取月份，与设置面板显示的「本月」一致。"""
    return time.strftime("%Y-%m", time.localtime(stamp))


class ProviderUsage:
    def __init__(self, paths: SyvrioPaths, clock: Callable[[], float] = time.time):
        self.paths = paths
        self.clock = clock

    def note(self, provider: str, kind: str) -> None:
        """记一次真实上游请求。计数失败只记一次诊断，不影响已经完成的上游调用。"""
        try:
            with transaction(self.paths) as db:
                # 升级前建立的主库没有这张表，第一次计数时补建。
                install(db)
                db.execute(
                    """INSERT INTO provider_usage(provider,kind,month,count) VALUES(?,?,?,1)
                    ON CONFLICT(provider,kind,month) DO UPDATE SET count=count+1""",
                    (provider, kind, usage_month(self.clock())),
                )
        except Exception as exc:
            record_once("degraded.search_usage_count", exc)

    def month(self, month: str | None = None) -> dict[tuple[str, str], int]:
        """返回 {(供应商, search|fetch): 次数}；没有任何计数时为空。"""
        month = month or usage_month(self.clock())
        try:
            with transaction(self.paths, write=False) as db:
                rows = db.execute(
                    "SELECT provider, kind, count FROM provider_usage WHERE month=?", (month,)
                ).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
            return {}
        return {(row[0], row[1]): row[2] for row in rows}
