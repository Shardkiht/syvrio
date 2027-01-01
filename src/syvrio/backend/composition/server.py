"""在常驻进程的整个生命周期内持有内部监听端口和 Vault。"""

from __future__ import annotations

import json
import secrets
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

from syvrio.backend.modules.memory import MemoryService

from ..infra.config import ConfigError, load_config
from ..infra.system.endpoint import client_paths, publish
from ..infra.system.lease import BackendLease

LOOPBACK = "127.0.0.1"


def serve_resident(
    config_path: Path | None,
    channel_factory: Callable[[MemoryService], Any],
    app_factory: Callable[..., Any],
) -> None:
    """channel_factory 接收 MemoryService 返回常驻通道；app_factory 以
    (owner, resident_token=token) 调用返回 FastAPI 应用。"""
    import uvicorn

    paths = client_paths(config_path)
    lease = BackendLease(paths)
    lease.acquire(timeout=0)
    try:
        config = load_config(config_path)
        if config.paths(paths.config_file) != paths:
            raise ConfigError("Vault 或 Runtime 在启动期间更改，请重新启动后端。")
        owner = channel_factory(MemoryService(config, config_path=paths.config_file))
        owner.startup(ownership=lease)
    except BaseException:
        lease.release()
        raise
    try:
        token = secrets.token_urlsafe(32)
        with socket.socket() as sock:
            sock.bind((LOOPBACK, 0))
            sock.listen()
            port = sock.getsockname()[1]
            app = app_factory(owner, resident_token=token)
            server = uvicorn.Server(uvicorn.Config(app, host=LOOPBACK, port=port, access_log=False))

            def stop_resident() -> None:
                # 尽快触发取消，缩短退出时仍持有 Vault 租约、等待活跃回合停止的时间。
                cancel_active = getattr(getattr(owner, "scheduling", None), "cancel_active", None)
                if callable(cancel_active):
                    cancel_active()
                server.should_exit = True

            app.state.stop_resident = stop_resident
            descriptor = publish(paths, port, token)
            try:
                server.run(sockets=[sock])
            finally:
                # 在本进程仍持有 Vault 租约时移除自己的服务描述文件。
                try:
                    if json.loads(descriptor.read_bytes()).get("token") == token:
                        descriptor.unlink(missing_ok=True)
                except (OSError, ValueError):
                    pass
    finally:
        owner.shutdown()
