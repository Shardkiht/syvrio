"""按需为浏览器网关启用限定单个账户的 ngrok 分享。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

import typer
import uvicorn
from fastapi import FastAPI

from syvrio.backend.entries.local.client import ResidentClient
from syvrio.backend.entries.local.contracts import WebShareConfig

from ...backend.shared.errors import SyvrioError
from .server import DEFAULT_HOST, run_server

# 启动后立刻退出说明配置或参数有问题（authtoken、域名、端口占用），连续几次就判定为致命错误。
_FATAL_WINDOW = 10.0
_MAX_FATAL_FAILURES = 3
# 启动初期恰好断网时，快速退出同样会连着发生，只有距首次启动过了宽限期才允许判致命，
# 否则 Wi-Fi 重连、休眠唤醒期间启动分享会在几秒内被误杀。
_FATAL_GRACE = 60.0
# 跑满致命窗口说明配置有效，此后连续快速退出多半是 authtoken 失效或域名不可用；
# 达到该次数后升级为明确的错误日志，避免分享长期不通却只有重试提示。
_UNSTABLE_ESCALATION = 20
# 运行中偶发断线按指数退避重启，封顶 30 秒；稳定运行超过该时长后重置退避。
_BACKOFF_BASE = 1.0
_BACKOFF_CAP = 30.0
_STABLE_WINDOW = 60.0
_BACKOFF_SLICE = 0.25
# 2**8 已远超封顶值，限制指数可避免长期断网后 restarts 涨成几千位的大整数运算。
_BACKOFF_MAX_EXPONENT = 8


def start_share(
    port: int,
    domain: str,
    github_id: str | None,
    yes: bool,
    config: Path | None,
) -> None:
    client = ResidentClient(config)
    share = WebShareConfig(**client.call("web_share", domain=domain, github_id=github_id))
    hostname, account = share.domain, share.github_user_id
    if not shutil.which("ngrok"):
        raise SyvrioError(
            "未找到 ngrok。请安装 ngrok v3，将其加入 PATH 并按 ngrok 指引配置 authtoken。"
        )
    typer.echo(f"HTTPS: https://{hostname}/   GitHub ID: {account}   Web: {DEFAULT_HOST}:{port}")
    if not yes:
        typer.confirm("保存此设置并通过 ngrok 开放这个 Web 网关？", default=False, abort=True)
    client.call("web_share", domain=hostname, github_id=account, save=True)
    run_server(DEFAULT_HOST, port, config_path=config, domains=[hostname], share=share)


def _policy_directory(share: WebShareConfig, port: int) -> Path:
    """按用户、域名与端口取固定目录：重启复用同一份，退出时清理，不再在 /tmp 堆积。"""
    getuid = getattr(os, "getuid", None)
    owner = str(getuid()) if getuid is not None else "user"
    digest = hashlib.sha256(f"{owner}:{share.domain}:{port}".encode()).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"syvrio-ngrok-{owner}-{digest}"


def _write_policy_file(directory: Path, policy: dict) -> Path:
    """在当前用户独享目录中写入 0600 权限的 policy.json，拒绝符号链接与他人的预占位目录。"""
    getuid = getattr(os, "getuid", None)
    uid = getuid() if getuid is not None else None
    try:
        directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    except FileExistsError:
        info = os.lstat(directory)
        if not stat.S_ISDIR(info.st_mode) or (uid is not None and info.st_uid != uid):
            raise SyvrioError(f"ngrok 策略目录不可信或非当前用户所有：{directory}") from None
    if uid is not None:
        os.chmod(directory, 0o700)
    path = directory / "policy.json"
    if path.is_symlink():
        raise SyvrioError(f"ngrok 策略文件不能是符号链接：{path}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if uid is not None:
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(policy, handle)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass  # fdopen 接管后可能已关闭句柄。
        raise
    return path


_PUBLIC_PWA_PATHS = (
    "/manifest.webmanifest",
    "/syvrio.svg",
    "/icon-192.png",
    "/icon-512.png",
    "/apple-touch-icon.png",
)


def run_shared_gateway(gateway: FastAPI, port: int, share: WebShareConfig) -> None:
    # 浏览器与系统桌面快捷方式拉取 manifest 和图标时通常不带 Cookie，放行这几个公开静态文件。
    public_paths = ", ".join(f"'{item}'" for item in _PUBLIC_PWA_PATHS)
    protected = f"!(req.method in ['GET', 'HEAD'] && req.url.path in [{public_paths}])"
    policy = {
        "on_http_request": [
            {
                "expressions": [protected],
                "actions": [{"type": "oauth", "config": {"provider": "github"}}],
            },
            {
                "expressions": [
                    f"{protected} && !(actions.ngrok.oauth.identity.provider_user_id in ['{share.github_user_id}'])"
                ],
                "actions": [{"type": "deny", "config": {"status_code": 403}}],
            },
        ]
    }
    directory = _policy_directory(share, port)
    path = directory / "policy.json"
    command = [
        "ngrok",
        "http",
        f"http://{DEFAULT_HOST}:{port}",
        "--url",
        f"https://{share.domain}",
        "--traffic-policy-file",
        str(path),
        "--inspect=false",
    ]
    server = _SharedServer(
        uvicorn.Config(gateway, host=DEFAULT_HOST, port=port, access_log=False),
        command,
        policy=policy,
        policy_dir=directory,
    )
    server.run()
    if server.failure:
        raise SyvrioError(server.failure)


class _SharedServer(uvicorn.Server):
    def __init__(
        self,
        config: uvicorn.Config,
        command: list[str],
        *,
        policy: dict | None = None,
        policy_dir: Path | None = None,
    ) -> None:
        super().__init__(config)
        self.command = command
        self.policy = policy
        self.policy_dir = policy_dir
        self.failure = ""
        self.agent: subprocess.Popen | None = None
        self.started_at = 0.0
        self.first_started_at = 0.0
        self.restarts = 0
        self.fatal_failures = 0
        self.unstable_runs = 0
        self.ever_stable = False

    def _spawn(self) -> None:
        self.agent = subprocess.Popen(self.command, stdin=subprocess.DEVNULL)
        self.started_at = time.monotonic()
        if not self.first_started_at:
            self.first_started_at = self.started_at

    async def _stop_agent(self) -> None:
        agent = self.agent
        if agent is None or agent.poll() is not None:
            return
        agent.terminate()
        try:
            await asyncio.to_thread(agent.wait, timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()
            await asyncio.to_thread(agent.wait)

    async def main_loop(self) -> None:
        # 只有网关已成功占用所选端口，Uvicorn 才会进入此循环；
        # 此时才落盘并在退出时清理策略目录，避免端口冲突的重复实例误删在跑实例的策略文件。
        owned_policy_dir = False
        if self.policy_dir is not None and self.policy is not None:
            try:
                _write_policy_file(self.policy_dir, self.policy)
            except (OSError, SyvrioError) as exc:
                self.failure = str(exc)
                return
            owned_policy_dir = True
        try:
            try:
                self._spawn()
            except OSError as exc:
                self.failure = f"ngrok 启动失败，请检查 PATH 和执行权限：{exc}"
                return
            try:
                await super().main_loop()
            finally:
                await self._stop_agent()
        finally:
            if owned_policy_dir and self.policy_dir is not None:
                shutil.rmtree(self.policy_dir, ignore_errors=True)

    async def _wait_backoff(self, delay: float) -> bool:
        """退避期间保持可退出，返回是否应停止。"""
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            if self.should_exit:
                return True
            await asyncio.sleep(min(_BACKOFF_SLICE, deadline - time.monotonic()))
        return self.should_exit

    async def on_tick(self, counter: int) -> bool:
        if await super().on_tick(counter):
            return True
        agent = self.agent
        if agent is None or (code := agent.poll()) is None:
            return False
        lifetime = time.monotonic() - self.started_at
        if lifetime < _FATAL_WINDOW:
            if not self.ever_stable:
                self.fatal_failures += 1
                elapsed = time.monotonic() - self.first_started_at
                if self.fatal_failures >= _MAX_FATAL_FAILURES and elapsed >= _FATAL_GRACE:
                    self.failure = (
                        f"ngrok 启动后立即退出（{code}），已连续失败 {self.fatal_failures} 次。"
                        "请检查 ngrok 的错误提示、authtoken 和域名。"
                    )
                    return True
            else:
                self.unstable_runs += 1
                if self.unstable_runs % _UNSTABLE_ESCALATION == 0:
                    logging.getLogger("uvicorn.error").error(
                        "ngrok 已连续 %d 次启动后立即退出，可能是 authtoken 失效或域名不可用；"
                        "网关会继续重试，请检查 ngrok 的错误提示。",
                        self.unstable_runs,
                    )
        else:
            # 跑满致命窗口说明配置有效，此后即便断网导致快速退出也继续退避重连而非杀停网关。
            self.ever_stable = True
            self.fatal_failures = 0
            self.unstable_runs = 0
            if lifetime >= _STABLE_WINDOW:
                self.restarts = 0
        delay = min(_BACKOFF_BASE * 2 ** min(self.restarts, _BACKOFF_MAX_EXPONENT), _BACKOFF_CAP)
        self.restarts += 1
        logging.getLogger("uvicorn.error").warning(
            "ngrok 退出（%s），%.1f 秒后重启（第 %d 次）", code, delay, self.restarts
        )
        if await self._wait_backoff(delay):
            return True
        try:
            self._spawn()
        except OSError as exc:
            self.failure = f"ngrok 重启失败，请检查 PATH 和执行权限：{exc}"
            return True
        return False
