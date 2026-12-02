"""后端进程所有权租约与本地常驻服务端点发现。"""

from __future__ import annotations

import json
import secrets
from pathlib import Path

import httpx

from ..persistence.locking import VaultLock, client_instance_lock


def physical_vault_lock(vault: Path) -> VaultLock:
    """按物理目录标识复用后端和离线核验的独占权。"""
    path = vault.resolve() / ".backend.lock"
    if path.is_symlink():
        raise ValueError("Invalid backend ownership lock.")
    return VaultLock(path)


class BackendLease:
    def __init__(self, paths):
        self.paths = paths
        self.runtime_lock = client_instance_lock(paths)
        self.vault_lock: VaultLock | None = None

    def acquire(self, timeout=0):
        self.paths.vault_dir.mkdir(parents=True, exist_ok=True)
        self.vault_lock = physical_vault_lock(self.paths.vault_dir)
        self.vault_lock.acquire(timeout)
        try:
            self.runtime_lock.acquire(timeout)
        except BaseException:
            self.vault_lock.release()
            self.vault_lock = None
            raise

    def release(self):
        try:
            self.runtime_lock.release()
        finally:
            if self.vault_lock:
                self.vault_lock.release()
                self.vault_lock = None

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


def discover(paths) -> tuple[str, str] | None:
    try:
        data = json.loads((paths.state_dir / "backend.json").read_text(encoding="utf-8"))
        port, token = data["port"], data["token"]
        if not isinstance(port, int) or not 0 < port <= 65535 or not isinstance(token, str):
            return None
        if not secrets.compare_digest(
            str(paths.vault_dir.resolve()).encode(), data["vault"].encode()
        ):
            return None
        base = f"http://127.0.0.1:{port}"
        with httpx.Client(trust_env=False, timeout=1) as client:
            check = client.get(base + "/api/resident", headers={"X-Syvrio-Token": token})
            if check.status_code == 200 and check.json().get("protocol") == 1:
                return base, token
    except (OSError, KeyError, ValueError, TypeError, AttributeError, httpx.HTTPError):
        pass
    return None
