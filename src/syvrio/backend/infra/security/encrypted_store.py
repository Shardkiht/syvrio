"""无桌面 keyring 或 systemd 的容器部署使用 AES-GCM 加密文件存储。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import stat
import sys
from pathlib import Path

from syvrio.backend.infra.base.errors import SyvrioError

from ..persistence.files import atomic_write
from ..persistence.paths import default_credentials_dir

FORMAT = "syvrio-credential-v1"
MAGIC = b"SYVRIO\x01"


class EncryptedCredentialError(SyvrioError):
    """容器文件凭据不可用；不泄露密钥或密文。"""


def enabled() -> bool:
    return os.environ.get("SYVRIO_CREDENTIAL_BACKEND", "").strip().lower() == "file"


def _check_directory(path: Path) -> None:
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or path.is_symlink()
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise EncryptedCredentialError(
            "The container credential directory must be private to its owner."
        )


def directory() -> Path:
    raw = os.environ.get("SYVRIO_CREDENTIALS_DIR")
    path = Path(raw) if raw else default_credentials_dir()
    if not path.is_absolute():
        raise EncryptedCredentialError("SYVRIO_CREDENTIALS_DIR must be an absolute path.")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_directory(path)
    return path


def credential_path(env_name: str) -> Path:
    from .credentials import _credential_path

    path = _credential_path(env_name)
    if path is None:
        raise EncryptedCredentialError("The encrypted file credential backend requires Linux.")
    return path


def _master_key() -> bytes:
    # 只读文件，不接受把主密钥放进环境变量、镜像或命令行。
    filename = os.environ.get("SYVRIO_CREDENTIAL_MASTER_KEY_FILE")
    if not filename:
        raise EncryptedCredentialError(
            "Encrypted file credentials require SYVRIO_CREDENTIAL_MASTER_KEY_FILE."
        )
    path = Path(filename)
    if not path.is_absolute():
        raise EncryptedCredentialError(
            "SYVRIO_CREDENTIAL_MASTER_KEY_FILE must be an absolute path."
        )
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise EncryptedCredentialError("The credential encryption key is missing.") from exc
    if sys.platform == "linux" and (
        not stat.S_ISREG(info.st_mode)
        or path.is_symlink()
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise EncryptedCredentialError(
            "The credential encryption key must be private to its owner."
        )
    raw = path.read_bytes()
    if not raw.strip():
        raise EncryptedCredentialError("The credential encryption key is empty.")
    try:
        if len(raw) == 32:
            return raw
        text = raw.decode("ascii").strip()
        if len(text) == 64:
            return bytes.fromhex(text)
        key = base64.b64decode(text, validate=True)
        if len(key) != 32:
            raise ValueError("wrong key length")
        return key
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise EncryptedCredentialError(
            "The credential encryption key must be 32 bytes, 64 hex digits, or base64."
        ) from exc


def encrypt(path: Path, value: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = _master_key()
    nonce = os.urandom(12)
    associated = f"{FORMAT}:{path.name}".encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, value, associated)
    # 密文包含格式、nonce、名称摘要与 GCM 标签；重命名条目后无法解密。
    envelope = {
        "format": FORMAT,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "name": hashlib.sha256(path.name.encode("utf-8")).hexdigest(),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }
    return MAGIC + json.dumps(envelope, separators=(",", ":")).encode("ascii")


def decrypt(path: Path, payload: bytes) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        if not payload.startswith(MAGIC):
            raise ValueError("unknown format")
        envelope = json.loads(payload[len(MAGIC) :])
        if (
            not isinstance(envelope, dict)
            or envelope.get("format") != FORMAT
            or envelope.get("name") != hashlib.sha256(path.name.encode("utf-8")).hexdigest()
        ):
            raise ValueError("invalid envelope")
        nonce = base64.b64decode(envelope["nonce"], validate=True)
        ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
        associated = f"{FORMAT}:{path.name}".encode("utf-8")
        return AESGCM(_master_key()).decrypt(nonce, ciphertext, associated)
    except (ValueError, TypeError, KeyError, binascii.Error, UnicodeError, InvalidTag) as exc:
        raise EncryptedCredentialError(
            "The saved credential cannot be decrypted. Restore its matching encryption key "
            "and filename, or remove it and save the API key again."
        ) from exc


def write(path: Path, value: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_directory(path.parent)
    atomic_write(path, encrypt(path, value) if value else b"")
    path.chmod(0o600)


def read(path: Path) -> bytes:
    payload = path.read_bytes()
    # 与 write(path, b"") 对称：删除凭据后留下空文件，表示没有可读取的值。
    if not payload:
        return b""
    return decrypt(path, payload)
