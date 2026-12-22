"""可重建的检索缓存各自使用 Runtime 数据库，不参加 Vault 的业务事务。"""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager
from typing import Literal

from syvrio.backend.infra.base.paths import SyvrioPaths

from .separate_database import SeparateDatabase

CacheName = Literal["vectors", "web-search", "keyword-tokens", "documents"]
# SQLite 的 application_id 存 4 字节有符号整数，用 ASCII 助记符按大端拼出，便于在文件头里直接认出归属。
_CACHE_SCHEMAS = {
    "vectors": SeparateDatabase(
        int.from_bytes(b"SYVC", "big"),
        "cache",
        (
            """CREATE TABLE IF NOT EXISTS vectors(
            memory_id TEXT NOT NULL, model TEXT NOT NULL, input_digest TEXT NOT NULL,
            dimensions INTEGER NOT NULL, vector BLOB NOT NULL, PRIMARY KEY(memory_id,model))""",
        ),
    ),
    "web-search": SeparateDatabase(
        int.from_bytes(b"SYSC", "big"),
        "cache",
        (
            """CREATE TABLE IF NOT EXISTS search_cache(
            cache_key TEXT PRIMARY KEY, expires REAL NOT NULL, result TEXT NOT NULL)""",
        ),
    ),
    "keyword-tokens": SeparateDatabase(
        int.from_bytes(b"SYKC", "big"),
        "cache",
        (
            """CREATE TABLE IF NOT EXISTS keyword_tokens(
            memory_id TEXT PRIMARY KEY, tokenizer_version TEXT NOT NULL,
            text_digest TEXT NOT NULL, tokens TEXT NOT NULL)""",
        ),
    ),
    "documents": SeparateDatabase(
        int.from_bytes(b"SYDC", "big"),
        "cache",
        (
            """CREATE TABLE IF NOT EXISTS document_text(
            sha256 TEXT NOT NULL, suffix TEXT NOT NULL, parser_version TEXT NOT NULL,
            text TEXT NOT NULL, PRIMARY KEY(sha256, suffix, parser_version))""",
        ),
    ),
}


def cache_transaction(
    paths: SyvrioPaths, name: CacheName, *, write: bool = True
) -> AbstractContextManager[sqlite3.Connection]:
    return _CACHE_SCHEMAS[name].transaction(paths.cache_dir / f"{name}.sqlite3", write=write)
