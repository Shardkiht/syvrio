"""上传文档抽取文本的 Runtime 可重建缓存：按原件 SHA-256、扩展名和解析版本核验。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from syvrio.backend.infra.base.paths import SyvrioPaths

from .cache_database import cache_transaction
from .documents import DocumentError

# 文本抽取、MarkItDown 或脱敏规则变化时递增，旧缓存不再命中。
PARSER_VERSION = "1"

_DIGEST = re.compile(r"[a-f0-9]{64}")


def file_digest(path: Path) -> str:
    """按原始字节计算原件 SHA-256。"""
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def document_suffix(path: Path, filename: str) -> str:
    """共享原件没有扩展名时，用附件原文件名确定解析格式。"""
    return path.suffix.lower() or Path(filename).suffix.lower()


def _check_digest(digest: str) -> None:
    if not _DIGEST.fullmatch(digest):
        raise DocumentError("Invalid attachment checksum.")


def cached_document_text(paths: SyvrioPaths, *, digest: str, suffix: str) -> str | None:
    _check_digest(digest)
    with cache_transaction(paths, "documents", write=False) as db:
        row = db.execute(
            "SELECT text FROM document_text WHERE sha256=? AND suffix=? AND parser_version=?",
            (digest, suffix, PARSER_VERSION),
        ).fetchone()
    return None if row is None else str(row["text"])


def store_document_text(paths: SyvrioPaths, *, digest: str, suffix: str, text: str) -> None:
    _check_digest(digest)
    with cache_transaction(paths, "documents") as db:
        db.execute(
            "INSERT OR REPLACE INTO document_text(sha256,suffix,parser_version,text)"
            " VALUES(?,?,?,?)",
            (digest, suffix, PARSER_VERSION, text),
        )
