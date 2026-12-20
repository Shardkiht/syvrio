"""Syvrio 顶层命令行总入口与离线运维启动器。"""

from .commands import _service, app, main

__all__ = ["app", "main", "_service"]
