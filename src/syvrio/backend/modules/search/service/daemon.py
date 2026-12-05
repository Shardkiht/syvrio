from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from syvrio.backend.infra.config import FetchConfig, SearchConfig
from syvrio.backend.modules.search.models import ProviderError, ProviderErrorKind
from syvrio.backend.modules.search.service.base import DEFAULT_FAKE_IP_CIDRS, DEFAULT_FAKE_IPV4

from .providers.catalog import OPEN_WEBSEARCH, uses_websearch_daemon
from .providers.open_websearch import launcher_available, npx_command

START_TIMEOUT = 20.0
HEALTH_TIMEOUT = 1.5
DEFAULT_LOG = Path(tempfile.gettempdir()) / "syvrio-open-websearch.log"


def daemon_health(base_url: str, timeout: float = HEALTH_TIMEOUT) -> bool:
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.get(f"{base_url.rstrip('/')}/health")
        if response.status_code != 200:
            return False
        payload = response.json()
        return isinstance(payload, dict) and payload.get("status") == "ok"
    except (httpx.HTTPError, ValueError):
        return False


def daemon_ready(search: SearchConfig) -> bool:
    """本机能否使用 open-websearch：daemon 已在运行，或找得到启动它的命令。

    先查 PATH，不发起请求；找不到启动命令（例如 daemon 跑在容器里）时，
    才按 HTTP 传输探一次 daemon 地址。
    """
    if launcher_available():
        return True
    return uses_websearch_daemon(search.transport) and daemon_health(search.base_url)


def ensure_daemon(
    base_url: str,
    *,
    timeout: float = START_TIMEOUT,
    log_path: Path | None = None,
    health_check=None,
    spawn=None,
    sleep=time.sleep,
) -> str:
    """确保 HTTP daemon 可用；返回 running / started，失败抛 ProviderError。"""
    parts = urlsplit(base_url)
    port = parts.port or 3000
    if parts.port is None and parts.hostname:
        # 未写端口时启动命令回退到 3000，健康检查也必须用同一端口。
        base_url = urlunsplit(
            (parts.scheme, f"{parts.hostname}:{port}", parts.path, parts.query, parts.fragment)
        )
    check = health_check or (lambda: daemon_health(base_url))
    if check():
        return "running"

    target_log = log_path or DEFAULT_LOG

    def default_spawn() -> None:
        installed = shutil.which("open-websearch")
        command = (
            npx_command(installed, ())
            if installed
            else npx_command("npx", ("-y", "open-websearch@latest"))
        ) + [
            "serve",
            "--port",
            str(port),
        ]
        _spawn_daemon(command, target_log)

    (spawn or default_spawn)()

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        sleep(0.3)
        if check():
            return "started"
    raise ProviderError(
        OPEN_WEBSEARCH,
        ProviderErrorKind.TIMEOUT,
        f"open-websearch 启动超时（{timeout:.0f}s），日志：{target_log}",
    )


def warm_search_daemon(search: SearchConfig, fetch: FetchConfig) -> str | None:
    if not search.auto_start or not uses_websearch_daemon(search.transport):
        return None
    search_uses_daemon = search.enabled and OPEN_WEBSEARCH in search.providers
    if search_uses_daemon or OPEN_WEBSEARCH in fetch.providers:
        return ensure_daemon(search.base_url)
    return None


def _daemon_fake_ip_cidrs() -> str:
    configured = os.environ.get("FAKE_IP_CIDRS")
    if configured is not None:
        return configured

    # open-websearch 2.2 遇到首个地址族不同的网段就会停止匹配。
    # UDP 套接字在此只查询系统是否有可用路由，无需发送数据包。
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as probe:
            probe.connect(("2001:2::1", 9))
    except OSError:
        return DEFAULT_FAKE_IPV4
    return DEFAULT_FAKE_IP_CIDRS


def _spawn_daemon(command: list[str], log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict = {}
    if os.name == "nt":
        # CREATE_NO_WINDOW 让 npx/cmd 不创建控制台窗口；syvrio 退出后进程仍独立常驻。
        # 不用 DETACHED_PROCESS：它会让 CREATE_NO_WINDOW 失效，可能重新弹出窗口。
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = startupinfo
    else:
        kwargs["start_new_session"] = True

    try:
        env = {**os.environ, "OPEN_WEBSEARCH_QUIET_STARTUP": "true"}
        env["FAKE_IP_CIDRS"] = _daemon_fake_ip_cidrs()
        with open(log_path, "ab") as log:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
                **kwargs,
            )
    except OSError as exc:
        raise ProviderError(
            OPEN_WEBSEARCH,
            ProviderErrorKind.NETWORK,
            f"无法启动 open-websearch：{exc}；日志：{log_path}",
        ) from exc
