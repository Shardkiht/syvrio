"""联网搜索供应商的本机实耗计数表与 LLM Token 用量日累计表。

新库随空库一同创建；升级前建立的 Vault 在第一次计数时按需补建。
因此不纳入 _check_layout 的强校验，旧库仍可正常打开。
"""

from __future__ import annotations

import sqlite3

TABLE = "provider_usage"
LLM_USAGE_TABLE = "llm_usage"


def install(db: sqlite3.Connection) -> None:
    db.execute(
        f"""CREATE TABLE IF NOT EXISTS {TABLE} (
            provider TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('search', 'fetch')),
            month TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(provider, kind, month)
        )"""
    )
    db.execute(
        f"""CREATE TABLE IF NOT EXISTS {LLM_USAGE_TABLE} (
            date TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            source TEXT NOT NULL,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            requests INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(date, provider, model, source)
        )"""
    )
