"""交接受管网关及其常驻服务，包括单独启动的常驻服务。"""

from __future__ import annotations

import sys
from collections.abc import Callable
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from uuid import uuid4

import httpx

from syvrio.backend.infra.base.paths import SyvrioPaths

from ...infra.config import load_config, resolve_config_path
from ...infra.observability.diagnostics import record_event
from ...infra.system.lease import BackendLease, discover
from . import update_installer as update
from .update_service import _save


def prepare_restart(
    client: httpx.Client, port: int, cleanup: ExitStack, *, paths: SyvrioPaths | None = None
) -> Callable[[], None]:
    response = client.get(f"http://127.0.0.1:{port}/api/update/instance")
    if response.status_code == 404:
        raise update.UpdateError(
            "resident", "The Web gateway does not expose its resident instance."
        )
    response.raise_for_status()
    gateway = response.json()
    if gateway["busy"]:
        raise update.UpdateError("busy", "Wait for all replies to finish and try again.")
    paths = paths or load_config().paths()
    resident = discover(paths)
    if resident is None:
        raise update.UpdateError("resident", "Cannot identify the configured Web resident.")
    base, token = resident
    headers = {"X-Syvrio-Token": token}
    direct = client.get(f"{base}/api/resident", headers=headers)
    direct.raise_for_status()
    if not gateway.get("instance") or direct.json().get("instance") != gateway["instance"]:
        raise update.UpdateError("resident", "This Vault belongs to a different Web service.")

    ticket = {"ticket": uuid4().hex}
    stopped = False

    def resume() -> None:
        if not stopped:
            try:
                client.post(f"{base}/api/resident/update_resume", headers=headers, json=ticket)
            except httpx.TransportError:
                pass  # 工作进程或连接丢失时，update.lock 也会释放准入限制。

    cleanup.callback(resume)
    drain = client.post(f"{base}/api/resident/update_drain", headers=headers, json=ticket)
    if drain.status_code == 409:
        raise update.UpdateError("busy", "Wait for active work to finish and try again.")
    drain.raise_for_status()

    def finish_stop() -> None:
        nonlocal stopped
        try:
            try:
                # 随网关运行的 systemd 子进程已一同停止。其他客户端启动的常驻服务
                # 仍持有租约，需要正常关闭。
                result = client.post(f"{base}/api/resident/shutdown", headers=headers, json={})
                result.raise_for_status()
            except httpx.TransportError:
                pass  # 下方还会核实所有权确已释放。
            lease = BackendLease(paths)
            lease.acquire(timeout=update.STOP_TIMEOUT)
            lease.release()
            stopped = True
        except (OSError, httpx.HTTPError) as exc:
            raise update.UpdateError(
                "resident", "The resident did not finish shutting down."
            ) from exc

    return finish_stop


def run_worker(
    version: str, root: Path, paths: SyvrioPaths, config_file: Path | None = None
) -> None:
    def report(progress: update.UpdateProgress) -> None:
        _save(root, "running", progress.message, progress)

    cfg_file = config_file or resolve_config_path(paths.config_file)
    try:
        result = update.update(
            root,
            *update.config_options(cfg_file),
            expected_version=version,
            on_progress=report,
            prepare_restart=partial(prepare_restart, paths=paths),
        )
    except Exception as exc:
        record_event("update.failed", exc)
        stage = exc.stage if isinstance(exc, update.UpdateError) else "installation"
        cause = exc.__cause__
        reason = {
            "health": "The new Web service did not become healthy.",
            "start": "The new service could not be started.",
            "switch": "The new executable could not be selected.",
        }.get(getattr(cause, "stage", ""), "The new service could not take over.")
        message = {
            "restored": f"{reason} The previous version is running again. See the service journal.",
            "rollback": "Update and rollback failed. Check the managed service on the host.",
            "busy": "Active work prevented the update. Wait for it to finish and try again.",
            "version": "The available release changed. Check for updates again.",
        }.get(stage, f"Update failed during {stage}. See the update service journal.")
        _save(root, "failed", message)
        raise
    except BaseException as exc:
        record_event("update.failed", exc)
        _save(root, "failed", "Update was interrupted before completion.")
        raise
    _save(root, "completed", result)


if __name__ == "__main__":
    version, root, vault, runtime, *rest = sys.argv[1:]
    cfg = Path(rest[0]) if rest else None
    run_worker(version, Path(root), SyvrioPaths(Path(vault), Path(runtime)), cfg)
