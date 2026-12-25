from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from syvrio.backend.infra.config import read_api_key
from syvrio.backend.infra.security import credentials, encrypted_store

pytestmark = pytest.mark.config


@pytest.fixture
def file_credentials(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir()
    key = private / "master.key"
    key.write_bytes(b"0" * 32)
    if os.name != "nt":
        key.chmod(0o600)
    monkeypatch.setenv("SYVRIO_CREDENTIAL_BACKEND", "file")
    monkeypatch.setenv("SYVRIO_CREDENTIALS_DIR", str(private / "credentials"))
    monkeypatch.setenv("SYVRIO_CREDENTIAL_MASTER_KEY_FILE", str(key))
    # Windows 不模拟 POSIX 权限；Linux 在容器内用实际文件系统验证所有权和权限位。
    if os.name == "nt":
        monkeypatch.setattr(credentials.sys, "platform", "linux")
        monkeypatch.setattr(credentials.os, "getuid", lambda: 10001, raising=False)
        monkeypatch.setattr(credentials.stat, "S_ISDIR", lambda mode: True)
        monkeypatch.setattr(credentials.stat, "S_ISREG", lambda mode: True)
        monkeypatch.setattr(
            Path,
            "lstat",
            lambda path: os.stat_result((0o600, 0, 0, 1, 10001, 10001, 0, 0, 0, 0)),
        )
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected command")
    )
    return private


def test_encrypted_file_credentials_round_trip_and_delete(file_credentials):
    path = encrypted_store.credential_path("SYNTHETIC_DOCKER_KEY")
    assert credentials.save_api_key("SYNTHETIC_DOCKER_KEY", "synthetic-secret")
    assert path.exists()
    assert path.parent.is_dir()
    assert path.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert b"synthetic-secret" not in path.read_bytes()
    assert read_api_key("SYNTHETIC_DOCKER_KEY") == "synthetic-secret"
    assert credentials.delete_api_key("SYNTHETIC_DOCKER_KEY")
    assert path.read_bytes() == b""
    assert credentials.get_password("SYNTHETIC_DOCKER_KEY") is None
    assert encrypted_store.read(path) == b""
    assert read_api_key("SYNTHETIC_DOCKER_KEY") == ""


def test_deleted_encrypted_credential_reads_empty_without_degraded_diagnostics(
    file_credentials, monkeypatch
):
    from syvrio.backend.infra.observability import diagnostics

    path = encrypted_store.credential_path("SYNTHETIC_DOCKER_KEY")
    assert credentials.save_api_key("SYNTHETIC_DOCKER_KEY", "synthetic-secret")
    assert credentials.delete_api_key("SYNTHETIC_DOCKER_KEY")
    events: list[str] = []
    monkeypatch.setattr(diagnostics, "record_once", lambda event, error: events.append(str(event)))
    assert encrypted_store.read(path) == b""
    assert credentials.get_password("SYNTHETIC_DOCKER_KEY") is None
    assert credentials.stored_key("SYNTHETIC_DOCKER_KEY") is None
    assert read_api_key("SYNTHETIC_DOCKER_KEY") == ""
    assert "degraded.keyring" not in events


def test_encrypted_file_credentials_do_not_use_native_keyring(file_credentials, monkeypatch):
    import keyring

    monkeypatch.setattr(keyring, "get_password", lambda *args: pytest.fail("native keyring read"))
    monkeypatch.setattr(keyring, "set_password", lambda *args: pytest.fail("native keyring write"))
    monkeypatch.setattr(
        keyring, "delete_password", lambda *args: pytest.fail("native keyring delete")
    )
    assert credentials.save_api_key("SYNTHETIC_DOCKER_KEY", "synthetic-secret")
    assert read_api_key("SYNTHETIC_DOCKER_KEY") == "synthetic-secret"
    assert credentials.delete_api_key("SYNTHETIC_DOCKER_KEY")


def test_wrong_key_or_renamed_credential_cannot_be_decrypted(file_credentials, monkeypatch):
    path = encrypted_store.credential_path("SYNTHETIC_DOCKER_KEY")
    assert credentials.save_api_key("SYNTHETIC_DOCKER_KEY", "synthetic-secret")
    other = file_credentials / "other.key"
    other.write_bytes(b"1" * 32)
    if os.name != "nt":
        other.chmod(0o600)
    monkeypatch.setenv("SYVRIO_CREDENTIAL_MASTER_KEY_FILE", str(other))
    # 新条目可以用新主密钥加密，但旧条目不能跨密钥读取。
    assert credentials.save_api_key("OTHER_DOCKER_KEY", "different-secret")
    assert read_api_key("OTHER_DOCKER_KEY") == "different-secret"
    assert read_api_key("SYNTHETIC_DOCKER_KEY") == ""
    monkeypatch.setenv("SYVRIO_CREDENTIAL_MASTER_KEY_FILE", str(file_credentials / "master.key"))
    assert read_api_key("SYNTHETIC_DOCKER_KEY") == "synthetic-secret"
    path.rename(path.with_name("RENAMED_KEY.cred"))
    assert read_api_key("RENAMED_KEY") == ""


def test_missing_encryption_key_does_not_fall_back_to_plaintext(file_credentials):
    path = encrypted_store.credential_path("SYNTHETIC_DOCKER_KEY")
    assert credentials.save_api_key("SYNTHETIC_DOCKER_KEY", "synthetic-secret")
    Path(os.environ["SYVRIO_CREDENTIAL_MASTER_KEY_FILE"]).unlink()
    assert read_api_key("SYNTHETIC_DOCKER_KEY") == ""
    assert not credentials.save_api_key("SYNTHETIC_DOCKER_KEY", "replacement")
    assert b"replacement" not in path.read_bytes()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permission bits")
def test_insecure_encryption_key_is_rejected(file_credentials):
    Path(os.environ["SYVRIO_CREDENTIAL_MASTER_KEY_FILE"]).chmod(0o644)
    assert not credentials.save_api_key("SYNTHETIC_DOCKER_KEY", "synthetic-secret")
