"""进程薄入口：解析命令行、启动诊断并调用常驻服务。
模块（modules/*）之间只经门面交互；entries/ 只做协议转换；顶层对象的创建与注入在 bootstrap/application/assembly.py，本文件只负责启动与转发。"""

from __future__ import annotations

import argparse

from syvrio.backend.bootstrap.lifecycle.endpoint import client_paths
from syvrio.backend.bootstrap.lifecycle.server import serve_resident
from syvrio.backend.entries.http.api_channel import APIChannel
from syvrio.backend.entries.http.routes import create_api
from syvrio.backend.infra.config import resolve_config_path
from syvrio.backend.infra.observability import diagnostics

__all__ = ["APIChannel", "create_api", "serve_resident", "main"]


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
            channel_factory=lambda service: APIChannel(service=service),
            app_factory=create_api,
        )
    finally:
        diagnostics.stop_diagnostics()


if __name__ == "__main__":
    main()
