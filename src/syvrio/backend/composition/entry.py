"""进程薄入口与 HTTP 通道装配：解析命令行、启动诊断并将宿主装配进 HTTP 通道。

模块（modules/*）之间只经门面交互；entries/ 只做协议转换；顶层对象的创建与注入在
bootstrap/application/assembly.py，本文件负责常驻通道接线与进程启动。"""

from __future__ import annotations

import argparse
from pathlib import Path

from syvrio.backend.composition.assembly import ResidentChannel, bind_resident_root
from syvrio.backend.composition.server import serve_resident
from syvrio.backend.entries.http.api_channel import APIChannel
from syvrio.backend.entries.http.routes import create_api
from syvrio.backend.infra.config import resolve_config_path
from syvrio.backend.infra.observability import diagnostics
from syvrio.backend.infra.system.endpoint import client_paths
from syvrio.backend.modules.memory import MemoryService

__all__ = ["APIChannel", "create_api", "create_api_channel", "serve_resident", "main"]


def create_api_channel(
    config_path: Path | None = None,
    service: MemoryService | None = None,
) -> APIChannel:
    """装配常驻宿主与 HTTP 协议通道，并注入子通道工厂。"""
    host = ResidentChannel(config_path=config_path, service=service, bind_root=False)
    channel = APIChannel(host)
    bind_resident_root(
        host,
        owner=channel,
        child_factory=lambda: APIChannel(ResidentChannel(parent=host)),
    )
    return channel


def main() -> None:
    parser = argparse.ArgumentParser(description="运行内部常驻后端服务。")
    parser.add_argument("--config", type=resolve_config_path)
    args = parser.parse_args()
    paths = client_paths(args.config)
    # 常驻后端独立启动，与客户端使用不同日志，避免多个进程轮转同一文件。
    diagnostics.start_diagnostics(paths.log_dir / "backend.log", latency_name="backend-latency.log")
    try:
        serve_resident(
            args.config,
            channel_factory=lambda service: create_api_channel(service=service),
            app_factory=create_api,
        )
    finally:
        diagnostics.stop_diagnostics()


if __name__ == "__main__":
    main()
