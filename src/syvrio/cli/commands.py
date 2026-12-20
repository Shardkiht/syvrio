"""Syvrio 顶层命令行入口：装配客户端业务命令与离线运维命令，并管理本地诊断生命周期。"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import click
import typer

from syvrio.backend.entries.local.client import ResidentClient

from .. import __version__
from ..backend.infra.observability.diagnostics import record_event, stop_diagnostics
from ..backend.infra.system.diagnostics import start_diagnostics
from ..backend.modules import system as maintenance
from ..clients.commands import register_client_commands
from ..clients.tui.launcher import run_chat
from ..clients.ui import console, padded
from .admin import register_admin_commands

app = typer.Typer(
    help="Syvrio — Local-first personal AI agent with persistent memory.",
    no_args_is_help=False,
    invoke_without_command=True,
    add_completion=False,
)


def _parse_config_option(value: str | Path | None) -> Path | None:
    if value is None:
        return None
    return maintenance.resolve_config_entry(value)


CONFIG_OPTION = typer.Option(
    None,
    "--config",
    "-c",
    parser=_parse_config_option,
    help="配置文件或配置目录路径",
)


@dataclass
class _Invocation:
    command: str = "unknown"


@app.callback()
def _root(
    ctx: typer.Context,
    version: bool = typer.Option(False, "--version", help="Show Syvrio version", is_eager=True),
) -> None:
    """无子命令时直接进入对话；非交互环境回退到帮助。"""
    if isinstance(ctx.obj, _Invocation):
        ctx.obj.command = ctx.invoked_subcommand or "chat"
    if version:
        typer.echo(f"Syvrio {__version__}")
        raise typer.Exit()
    if ctx.invoked_subcommand is not None:
        return
    if not sys.stdin.isatty():
        console.print(ctx.get_help())
        return
    service = _service(None)
    try:
        run_chat(service)
    except Exception as exc:
        record_event("tui.failed", exc)
        console.print(padded(f"[#b8b8b8]无法启动对话界面：{exc}[/]"))
        console.print(ctx.get_help())


def _service(config: Path | None) -> ResidentClient:
    return ResidentClient(config)


register_admin_commands(
    app,
    config_option=CONFIG_OPTION,
    get_service=lambda config: _service(config),
    record_event_fn=lambda *args, **kwargs: record_event(*args, **kwargs),
)
register_client_commands(
    app,
    config_option=CONFIG_OPTION,
    get_service=lambda config: _service(config),
)


def main() -> None:
    # Windows 管道默认使用本地代码页，可能无法输出帮助文本。
    # 保留原生控制台处理，JSON、MCP 和重定向的 CLI 输出使用 UTF-8。
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if not stream.isatty() and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")
    config_file = None
    arguments = sys.argv[1:]
    for index, argument in enumerate(arguments):
        if argument == "--":
            break
        if argument in {"--config", "-c"} and index + 1 < len(arguments):
            config_file = maintenance.resolve_config_entry(arguments[index + 1])
        elif argument.startswith("--config="):
            config_file = maintenance.resolve_config_entry(argument.split("=", 1)[1])
    start_diagnostics(config_file)
    invocation = _Invocation()
    try:
        app(obj=invocation)
    except (typer.Exit, click.Abort):
        # 主动退出（fail()、--version 或在提示时按 Ctrl+C）属于正常控制流程。
        # 调用 fail() 时若传入 exc，原始错误已在退出前记入 cli.failed，重复记录会掩盖原因。
        raise
    except Exception as exc:
        record_event("cli.failed", exc, command=invocation.command)
        raise
    finally:
        stop_diagnostics()


if __name__ == "__main__":
    main()
