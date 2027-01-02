"""离线运维、进程启停与配置向导子命令：属于顶层启动器（cli/），独立于纯客户端层。"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer

from syvrio.backend.entries.local.client import ResidentClient
from syvrio.backend.entries.local.contracts import SyvrioError
from syvrio.backend.infra.base.errors import ErrorMessage

from .. import __version__
from ..backend.modules import system as maintenance
from ..clients.ui import console, fail


def register_admin_commands(
    app: typer.Typer,
    *,
    config_option: Any,
    get_service: Callable[[Path | None], ResidentClient],
    record_event_fn: Callable[..., Any],
) -> None:
    """将离线维护、配置向导、进程启停与网关启动命令注册到主 Typer 应用。"""

    @app.command()
    def backup(
        destination: Annotated[
            Path | None,
            typer.Argument(
                help="可选目标目录；省略时在与 vault 同级的 backups/ 生成在线 .zip 快照"
            ),
        ] = None,
        status_only: bool = typer.Option(False, "--status", help="查看定时备份计划与快照状态"),
        config: Path | None = config_option,
    ):
        """生成在线 .zip 快照、查看备份状态，或将完整离线副本复制到新目录。"""
        if status_only and destination is not None:
            raise typer.BadParameter(ErrorMessage.BACKUP_DESTINATION_CONFLICTS_WITH_STATUS)
        if destination is not None:
            typer.echo(maintenance.backup_database(config, destination))
            return
        client = get_service(config)
        if status_only:
            info = client.call("backup_status")
            console.print(
                f"定时备份：{'开启' if info['enabled'] else '关闭'} · {info['schedule']} · 保留 {info['keep']} 份"
            )
            console.print(
                f"已有快照 {info['backup_count']} 份 · 最新：{info['latest_file'] or '无'}"
            )
            if info.get("last_backup_at"):
                console.print(f"上次成功：{info['last_backup_at']}")
            if info.get("next_backup_at"):
                console.print(f"下次计划：{info['next_backup_at']}")
            if info.get("last_error"):
                console.print(f"[#b8b8b8]最近错误：{info['last_error']}[/]")
            return
        result = client.call("backup")
        if result["status"] != "ok":
            fail(result.get("error") or "备份失败。")
        size_kb = max(1, round(result["size"] / 1024))
        extra = f"（已清理 {result['pruned']} 份旧快照）" if result.get("pruned") else ""
        console.print(f"快照已保存：{result['filename']}（{size_kb} KB）{extra}")

    @app.command()
    def restore(source: Path, destination: Path):
        """核验目录备份或 .zip 快照并还原到新的 Vault 目录。"""
        typer.echo(maintenance.restore_database(source, destination))

    @app.command("verify-attachments")
    def verify_attachments(
        vault: Annotated[Path, typer.Option("--vault")],
        config: Path | None = config_option,
    ) -> None:
        """按会话清单核验附件的文件大小和 SHA-256。"""
        try:
            checked, errors = maintenance.verify_local_attachments(
                vault,
                remote_verify=lambda endpoint: ResidentClient.from_endpoint(endpoint).call(
                    "verify_attachments"
                ),
                config_path=config,
            )
        except maintenance.MaintenanceError as exc:
            fail(str(exc), exc=exc)
        for detail in errors:
            typer.echo(detail, err=True)
        typer.echo(f"Verified {checked} attachment(s), {len(errors)} error(s).")
        if errors:
            raise typer.Exit(code=1)

    @app.command()
    def update(
        config: Path | None = config_option,
        verify_install: bool = typer.Option(
            False,
            "--verify-install",
            hidden=True,
            help="核验当前安装包的可执行入口与内置 Web 资源是否就绪。",
        ),
    ) -> None:
        """从 PyPI 更新受管理的 Syvrio Web 服务。"""
        if verify_install:
            from ..clients.web.assets import WebAssets

            if not WebAssets.bundled().ready:
                typer.echo("Bundled Web assets (index.html) are missing.", err=True)
                raise typer.Exit(code=1)
            typer.echo(f"Syvrio {__version__}")
            raise typer.Exit()

        from ..clients.ui import show_update_progress

        try:
            with show_update_progress() as display:
                result = maintenance.update_managed(on_progress=display, config_path=config)
        except Exception as exc:
            record_event_fn("update.failed", exc)
            typer.echo(f"更新失败：{exc}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(result)

    @app.command()
    def init(
        vault: Annotated[Path | None, typer.Option("--vault", help="记忆库目录")] = None,
        config: Path | None = config_option,
        force: bool = typer.Option(False, "--force", help="目标目录非空且不是记忆库时仍然继续"),
    ) -> None:
        """初始化记忆库。"""
        try:
            result = maintenance.initialize_configured_vault(config, vault, force=force)
        except maintenance.MaintenanceError as exc:
            fail(str(exc), exc=exc)
        console.print(f"记忆库已就绪：{result['vault']}")
        console.print(f"配置文件：{result['config_path']}")

    @app.command()
    def setup(
        config: Path | None = config_option,
    ) -> None:
        """交互式配置模型、搜索与网页抓取 API。"""
        from .setup import run_setup

        try:
            result = run_setup(config)
        except KeyboardInterrupt:
            fail("已取消。")
            return
        except SyvrioError as exc:
            fail(f"配置失败：{exc}", exc=exc)
            return
        console.print(f"配置已保存：{result['config_path']}")
        if result.get("mode") == "search":
            console.print(f"Search providers：{result['search_providers']}")
            console.print(f"Fetch providers：{result['fetch_providers']}")
            for message in result["messages"]:
                console.print(message)
            return
        console.print(
            f"供应商：{result['base_url']} · 模型：{result['model']} · provider：{result['provider']}"
        )
        console.print(
            f"上下文：{result['context_window']} · 思考档位：{result['thinking_selection'] or '默认'}"
        )
        if result["key_saved"]:
            console.print("[bold]API Key 已保存到系统凭据[/]")
        elif result["keyring_error"]:
            console.print(f"[#b8b8b8]{result['keyring_error']}[/]")
        if result["checked"]:
            console.print(f"[bold]连接测试：{result['check_detail']}[/]")
        elif result["base_url"]:
            console.print(f"[dim]{result['check_detail']}[/dim]")
        if result["initialized"]:
            console.print(f"[bold]记忆库已初始化：{result['vault']}[/]")

    @app.command()
    def serve(
        config: Path | None = config_option,
    ) -> None:
        """以 stdio 启动 MCP server。"""
        service = get_service(config)
        from syvrio.backend.entries.mcp.server import build_server

        build_server(client=service).run()

    @app.command("backend")
    def backend_command(
        action: str = typer.Argument("status", help="run / start / status / stop"),
        config: Path | None = config_option,
    ) -> None:
        """查看、启动或关闭此 Vault 的常驻后端。"""
        from ..backend.infra.system.endpoint import client_paths, connect
        from ..backend.infra.system.lease import discover

        if action == "run":
            from ..backend.composition.entry import (
                create_api,
                create_api_channel,
                serve_resident,
            )

            serve_resident(
                config,
                channel_factory=lambda service: create_api_channel(service=service),
                app_factory=create_api,
            )
            return
        paths = client_paths(config)
        if action == "start":
            base, _ = connect(paths)
            typer.echo(f"Running: {base}")
        elif action == "status":
            found = discover(paths)
            typer.echo(f"Running: {found[0]}" if found else "Stopped")
        elif action == "stop":
            if found := discover(paths):
                import httpx

                with httpx.Client(trust_env=False, timeout=10) as client:
                    response = client.post(
                        found[0] + "/api/resident/shutdown",
                        headers={"X-Syvrio-Token": found[1]},
                        json={},
                    )
                    response.raise_for_status()
                typer.echo("Shutdown requested.")
            else:
                typer.echo("Stopped")
        else:
            fail("Choose run, start, status or stop.")

    @app.command()
    def web(
        action: str | None = typer.Argument(None, help="share：通过 ngrok 和 GitHub 登录分享 Web"),
        github_id: str | None = typer.Option(
            None, "--github-id", help="share：唯一允许的 GitHub 数字账号 ID"
        ),
        yes: bool = typer.Option(False, "--yes", help="share：确认开放指定域名，适用于服务启动"),
        host: str = typer.Option("127.0.0.1", "--host", help="监听地址；默认仅 loopback"),
        port: int = typer.Option(
            8746,
            "--port",
            envvar="SYVRIO_WEB_PORT",
            min=1,
            max=65535,
            help="服务端口 / 远程访问端口",
        ),
        domain: str = typer.Option(
            "", "--domain", help="本地域名；写入 hosts 映射并放行 Host/Origin"
        ),
        domain_ip: str = typer.Option(
            "127.0.0.1", "--domain-ip", help="域名映射目标 IP；远程 Tailscale 填 100.x.y.z"
        ),
        map_only: bool = typer.Option(
            False, "--map-only", help="只写 hosts 映射并打印地址，不启动本机服务（远程访问）"
        ),
        remove_domain: bool = typer.Option(
            False, "--remove-domain", help="删除该域名的 hosts 映射"
        ),
        map_hosts: bool = typer.Option(
            True, "--hosts/--no-hosts", help="是否自动更新系统 hosts 文件"
        ),
        config: Path | None = config_option,
    ) -> None:
        """启动私有 Web 客户端，或为本机/远程实例配置本地域名映射。"""
        from ..backend.infra.system.hosts import (
            ensure_hosts_mapping,
            normalize_domain,
            remove_hosts_mapping,
        )
        from ..clients.web.server import run_server

        if action == "share":
            from ..clients.web.share import start_share

            if host != "127.0.0.1" or map_only or remove_domain or domain_ip != "127.0.0.1":
                fail("web share 仅使用 127.0.0.1 网关，无需 hosts 映射。")
            try:
                start_share(port, domain, github_id, yes, config)
            except SyvrioError as exc:
                fail(str(exc), exc=exc)
            return
        if action is not None or github_id is not None or yes:
            fail("使用 syvrio web 或 syvrio web share --help。")
        domains: list[str] = []
        if domain.strip() or map_only or remove_domain:
            try:
                name = normalize_domain(domain)
                ipaddress.ip_address(domain_ip)
            except ValueError as exc:
                fail(str(exc), exc=exc)
                return
            domains.append(name)
            if remove_domain:
                typer.echo(f"[hosts] {remove_hosts_mapping(name, domain_ip).message}")
                return
            if map_hosts:
                typer.echo(f"[hosts] {ensure_hosts_mapping(name, domain_ip).message}")
            else:
                typer.echo(f"[hosts] Add manually: {domain_ip}\t{name}")
            suffix = "" if port == 80 else f":{port}"
            typer.echo(f"Web URL: http://{name}{suffix}/")
            if domain_ip != "127.0.0.1":
                typer.echo(
                    "Remote note: the remote host must allow this hostname in "
                    "SYVRIO_WEB_ALLOWED_HOSTS. If it uses Tailscale Serve HTTPS, "
                    "open https://<machine>.<tailnet>.ts.net/ instead (a local alias "
                    "will not match the Tailscale certificate)."
                )
            if map_only:
                return
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host.lower() == "localhost"
        if not loopback:
            typer.echo(
                "Warning: a non-loopback --host exposes the Web API without authentication. "
                "Host/Origin checks only block cross-site requests, not direct network access. "
                "Restrict the network (e.g. Tailscale) or keep --host 127.0.0.1."
            )
        try:
            run_server(host, port, config_path=config, domains=domains)
        except RuntimeError as exc:
            fail(str(exc), exc=exc)
