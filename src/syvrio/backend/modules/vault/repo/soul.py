"""Soul 人设的 SQLite 主库持久化与旧版 SOUL.md 自动迁移。"""

from __future__ import annotations

from pathlib import Path

from ....infra.persistence.database import database_path, transaction
from ....shared.errors import ErrorMessage
from ....shared.paths import SyvrioPaths
from ....shared.time import utc_timestamp

# 新 Vault 的默认人设和聊天缺省人设使用同一份文本。
DEFAULT_PERSONA = "你是用户的个人记忆助手，运行在本地终端，拥有跨会话的长期记忆。"

SOUL_FILENAME = "SOUL.md"
SOUL_MAX_TOKENS = 2000


def _to_paths(location: SyvrioPaths | Path) -> SyvrioPaths:
    if isinstance(location, SyvrioPaths):
        return location
    return SyvrioPaths(location, location)


def _normalize(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.endswith("\n"):
        normalized = normalized[:-1]
    return normalized


def _read_legacy_soul_file(vault_dir: Path, *, strict: bool) -> str | None:
    """读取既有 Vault 根目录残留的 SOUL.md，用于首次升级导入或未初始化兜底。"""
    path = vault_dir / SOUL_FILENAME
    if path.is_symlink():
        if strict:
            raise ValueError(ErrorMessage.SOUL_FILE_CANNOT_BE_A_SYMLINK)
        return None
    if not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    except UnicodeDecodeError:
        # 记事本 ANSI（中文系统即 GBK）保存的场景；gbk 编码全平台内置，
        # 不用 Windows 专属的 mbcs——英文系统的 cp1252 解不了 GBK。
        try:
            raw = path.read_text(encoding="gbk")
        except (UnicodeDecodeError, OSError) as exc:
            if strict:
                raise ValueError(
                    ErrorMessage.COULD_NOT_DECODE_THE_TEXT_CONVERT_IT_TO_UTF_8
                ) from exc
            return None
    if "\x00" in raw:
        if strict:
            raise ValueError(ErrorMessage.SOUL_TEXT_CONTAINS_NULL_BYTES)
        return None
    return _normalize(raw)


def ensure_soul_initialized(paths: SyvrioPaths, *, seed_default: bool = True) -> None:
    """确保主库 soul 表已有记录：优先无感导入既有 SOUL.md（不删原文件），否则写入默认人设。"""
    with transaction(paths) as db:
        if db.execute("SELECT 1 FROM soul WHERE singleton=1").fetchone():
            return
        legacy = _read_legacy_soul_file(paths.vault_dir, strict=False)
        if legacy is not None:
            body = legacy
        elif seed_default:
            body = DEFAULT_PERSONA
        else:
            return
        db.execute(
            "INSERT INTO soul(singleton, body, updated_at) VALUES(1, ?, ?)",
            (body, utc_timestamp()),
        )


def load_persona(location: SyvrioPaths | Path) -> str:
    """读取主库中的人设正文；若尚未写入则回退读取旧版 SOUL.md，缺失或为空返回空串。"""
    paths = _to_paths(location)
    if database_path(paths).is_file():
        with transaction(paths, write=False) as db:
            row = db.execute("SELECT body FROM soul WHERE singleton=1").fetchone()
            if row is not None:
                return str(row["body"]).strip()
    legacy = _read_legacy_soul_file(paths.vault_dir, strict=False)
    return legacy.strip() if legacy is not None else ""


def read_soul_document(location: SyvrioPaths | Path) -> tuple[str, bool]:
    """读取完整编辑文本与存在状态。"""
    paths = _to_paths(location)
    if database_path(paths).is_file():
        with transaction(paths, write=False) as db:
            row = db.execute("SELECT body FROM soul WHERE singleton=1").fetchone()
            if row is not None:
                return str(row["body"]), True
    legacy = _read_legacy_soul_file(paths.vault_dir, strict=True)
    if legacy is not None:
        return legacy, True
    return "", False


def save_soul_document(location: SyvrioPaths | Path, text: str) -> str:
    """校验并规范化人设正文，原子写入主库 soul 表。"""
    if "\x00" in text:
        raise ValueError(ErrorMessage.SOUL_TEXT_CONTAINS_NULL_BYTES)
    paths = _to_paths(location)
    normalized = _normalize(text)
    with transaction(paths) as db:
        db.execute(
            """INSERT INTO soul(singleton, body, updated_at) VALUES(1, ?, ?)
               ON CONFLICT(singleton) DO UPDATE SET body=excluded.body, updated_at=excluded.updated_at""",
            (normalized, utc_timestamp()),
        )
    return normalized
