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
from typing import Any

import httpx
import typer
import uvicorn
from fastapi import FastAPI

from syvrio.backend.entries.local.client import ResidentClient
from syvrio.backend.entries.local.contracts import (
    DEFAULT_NGROK_ROUTE_KEY,
    SyvrioError,
    WebShareConfig,
    current_route_urls,
    normalize_route_key,
    route_key_for_url,
    route_url_for_key,
)

from .ngrok_route import (
    DRAIN_TIMEOUT_DETAIL,
    GatewayActivity,
    NgrokRouteController,
    build_ngrok_command,
    discover_default_ngrok_config,
    parse_ngrok_log_line,
    write_route_overlay,
)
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


def _initial_route_key(share: WebShareConfig) -> str:
    try:
        preferred = normalize_route_key(share.preferred_route)
    except ValueError:
        preferred = ""
    return preferred or DEFAULT_NGROK_ROUTE_KEY


async def _query_backend_busy(port: int) -> bool:
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=2.0) as client:
            response = await client.get(f"http://{DEFAULT_HOST}:{port}/api/health")
            if response.status_code != 200:
                return False
            payload = response.json()
            return bool(payload.get("busy")) if isinstance(payload, dict) else False
    except Exception:
        return False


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
    route_key = _initial_route_key(share)
    base_config = discover_default_ngrok_config()
    command = build_ngrok_command(
        port,
        share.domain,
        path,
        route_overlay=directory / f"route-{route_key}.yml",
        base_config=base_config,
        pooling=True,
        json_log=True,
    )
    existing_activity = getattr(getattr(gateway, "state", None), "activity", None)
    activity = (
        existing_activity if isinstance(existing_activity, GatewayActivity) else GatewayActivity()
    )
    gateway.state.activity = activity
    server = _SharedServer(
        uvicorn.Config(gateway, host=DEFAULT_HOST, port=port, access_log=False),
        command,
        policy=policy,
        policy_dir=directory,
        share=share,
        port=port,
        activity=activity,
    )
    controller = NgrokRouteController(
        share,
        activity,
        server.switch_route,
        is_busy_fn=lambda: _query_backend_busy(port),
    )
    server.route_controller = controller
    gateway.state.route_controller = controller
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
        share: WebShareConfig | None = None,
        port: int | None = None,
        activity: GatewayActivity | None = None,
        route_controller: NgrokRouteController | None = None,
    ) -> None:
        super().__init__(config)
        self.command = command
        self.policy = policy
        self.policy_dir = policy_dir
        self.share = share
        self.port = port
        self.activity = activity if activity is not None else GatewayActivity()
        self.route_controller = route_controller
        self.failure = ""
        self.agent: subprocess.Popen | None = None
        self.started_at = 0.0
        self.first_started_at = 0.0
        self.restarts = 0
        self.fatal_failures = 0
        self.unstable_runs = 0
        self.ever_stable = False
        self.pooling_supported = True
        self._switching = False
        # 快切停掉旧进程后若新进程与回滚都失败，置位以便 on_tick 按退避重新拉起隧道。
        self._needs_restart = False
        self._switch_lock = asyncio.Lock()
        self._drain_task: asyncio.Task | None = None
        self._signals: dict[int, dict[str, Any]] = {}
        self.route_key = self._initial_key(command, share, route_controller)

    @staticmethod
    def _initial_key(
        command: list[str],
        share: WebShareConfig | None,
        controller: NgrokRouteController | None,
    ) -> str:
        if controller is not None and getattr(controller, "current_key", ""):
            return str(controller.current_key)
        if share is not None:
            try:
                preferred = normalize_route_key(share.preferred_route)
            except ValueError:
                preferred = ""
            if preferred:
                return preferred
        known_routes = current_route_urls()
        for item in command:
            name = Path(str(item)).name
            if name.startswith("route-") and name.endswith(".yml"):
                key = name[len("route-") : -len(".yml")]
                if key in known_routes:
                    return key
        return DEFAULT_NGROK_ROUTE_KEY

    def _new_signal(self) -> dict[str, Any]:
        return {
            "started": asyncio.Event(),
            "pooling_unsupported": asyncio.Event(),
            "ended": asyncio.Event(),
            "message": "",
            "events": [],
        }

    def _start_process(
        self, command: list[str]
    ) -> tuple[subprocess.Popen, asyncio.Task | None, dict[str, Any]]:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        signal = self._new_signal()
        self._signals[id(proc)] = signal
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            drain_task: asyncio.Task | None = None
        else:
            drain_task = loop.create_task(self._drain_stdout(proc))
        return proc, drain_task, signal

    async def _drain_stdout(self, proc: Any, signal: dict[str, Any] | None = None) -> None:
        """持续排空子进程 stdout，避免管道缓冲写满后 ngrok 挂起。"""
        sig = signal if signal is not None else self._signals.get(id(proc))
        stream = getattr(proc, "stdout", None)
        if stream is None:
            if sig is not None:
                sig["ended"].set()
            return
        try:
            while True:
                line = await asyncio.to_thread(stream.readline)
                if not line:
                    break
                if isinstance(line, bytes):
                    line = line.decode("utf-8", errors="replace")
                text = str(line)
                parsed = parse_ngrok_log_line(text)
                event = ""
                detail = ""
                if parsed is not None:
                    event = str(parsed.get("event") or "")
                    detail = str(
                        parsed.get("msg") or parsed.get("err") or parsed.get("error") or ""
                    )
                if not event:
                    lower = text.lower()
                    if "started tunnel" in lower:
                        event = "started"
                    elif (
                        "err_ngrok_108" in lower
                        or "unknown flag" in lower
                        or "pooling-enabled" in lower
                    ):
                        event = "pooling_unsupported"
                    elif "session closed" in lower:
                        event = "session_closed"
                    elif "reconnecting" in lower:
                        event = "reconnecting"
                    if not detail:
                        detail = text.strip()
                if sig is not None:
                    if event == "started":
                        sig["started"].set()
                    elif event == "pooling_unsupported":
                        sig["message"] = detail or "ERR_NGROK_108"
                        sig["pooling_unsupported"].set()
                    elif event in {"reconnecting", "session_closed"}:
                        sig["events"].append(event)
                    elif not sig["message"] and detail:
                        lower_detail = detail.lower()
                        level = str(parsed.get("lvl") or "").lower() if parsed else ""
                        if (
                            level.startswith("err")
                            or "error" in lower_detail
                            or "failed" in lower_detail
                        ):
                            sig["message"] = detail
        except asyncio.CancelledError:
            raise
        finally:
            if sig is not None:
                sig["ended"].set()

    async def _cancel_drain(self, task: asyncio.Task | None) -> None:
        if task is None:
            return
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _terminate_process(
        self,
        proc: Any,
        drain_task: asyncio.Task | None,
        wait_timeout: float,
    ) -> None:
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        await asyncio.to_thread(proc.wait, timeout=wait_timeout)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try:
                            await asyncio.to_thread(proc.wait, timeout=2.0)
                        except subprocess.TimeoutExpired:
                            pass
            except OSError:
                pass
            self._signals.pop(id(proc), None)
        await self._cancel_drain(drain_task)

    def _spawn(self) -> None:
        proc, drain_task, _ = self._start_process(self.command)
        self.agent = proc
        self._drain_task = drain_task
        self.started_at = time.monotonic()
        if not self.first_started_at:
            self.first_started_at = self.started_at

    async def _stop_agent(self) -> None:
        await self._terminate_process(self.agent, self._drain_task, 5.0)
        self._drain_task = None

    def _resolve_policy_path(self) -> Path | None:
        if self.policy_dir is not None:
            return self.policy_dir / "policy.json"
        args = self.command
        if "--traffic-policy-file" in args:
            index = args.index("--traffic-policy-file")
            if index + 1 < len(args):
                return Path(args[index + 1])
        return None

    def _resolve_port(self) -> int | None:
        if self.port is not None:
            return int(self.port)
        args = self.command
        if len(args) >= 3 and "://127.0.0.1:" in str(args[2]):
            try:
                return int(str(args[2]).rsplit(":", 1)[1].split("/", 1)[0])
            except ValueError:
                return None
        return None

    def _resolve_domain(self) -> str:
        if self.share is not None and self.share.domain:
            return self.share.domain
        args = self.command
        if "--url" in args:
            index = args.index("--url")
            if index + 1 < len(args):
                return str(args[index + 1]).removeprefix("https://")
        return ""

    async def _wait_for_started(
        self,
        proc: Any,
        signal: dict[str, Any],
        timeout: float,
    ) -> tuple[str, str]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            if signal["pooling_unsupported"].is_set():
                return (
                    "pooling_unsupported",
                    str(signal.get("message") or "ngrok 不支持 --pooling-enabled"),
                )
            if signal["started"].is_set():
                return "started", ""
            if self.should_exit:
                return "failed", "网关正在退出，已取消 ngrok 启动。"
            if signal["ended"].is_set() or proc.poll() is not None:
                if not signal["ended"].is_set():
                    try:
                        await asyncio.wait_for(signal["ended"].wait(), timeout=0.2)
                    except asyncio.TimeoutError:
                        pass
                if signal["pooling_unsupported"].is_set():
                    continue
                if signal["started"].is_set():
                    return "started", ""
                code = proc.poll()
                message = str(signal.get("message") or "").strip()
                return "failed", message or f"ngrok 启动失败（退出码 {code}）。"
            remaining = deadline - loop.time()
            if remaining <= 0:
                return "timeout", "等待 ngrok 新节点就绪超时。"
            try:
                await asyncio.wait_for(signal["started"].wait(), timeout=min(0.1, remaining))
            except asyncio.TimeoutError:
                pass

    def _activate_agent(
        self, proc: Any, command: list[str], drain_task: asyncio.Task | None, key: str
    ) -> None:
        self.agent = proc
        self.command = command
        self._drain_task = drain_task
        self.started_at = time.monotonic()
        self.restarts = self.fatal_failures = self.unstable_runs = 0
        self.ever_stable = True
        self.route_key = key
        self._needs_restart = False

    def _prepare_route_command(
        self,
        key: str,
        ctx: tuple[int, str, Path, Path, Path | None],
        *,
        pooling: bool,
    ) -> list[str]:
        port, domain, policy_path, policy_dir, base_config = ctx
        overlay = write_route_overlay(
            policy_dir, key, route_url_for_key(key), base_config=base_config
        )
        return build_ngrok_command(
            port,
            domain,
            policy_path,
            route_overlay=overlay,
            base_config=base_config,
            pooling=pooling,
            json_log=True,
        )

    async def _switch_pooled(
        self,
        key: str,
        ctx: tuple[int, str, Path, Path, Path | None],
        drain_timeout: float,
    ) -> tuple[bool, str, bool]:
        try:
            command = self._prepare_route_command(key, ctx, pooling=True)
        except (OSError, SyvrioError, ValueError) as exc:
            return False, f"写入 ngrok 线路配置失败：{exc}", False
        try:
            proc, drain_task, signal = self._start_process(command)
        except OSError as exc:
            return False, f"ngrok 启动失败，请检查 PATH 和执行权限：{exc}", False
        activated = False
        try:
            status, detail = await self._wait_for_started(proc, signal, 20.0)
            if status == "pooling_unsupported":
                await self._terminate_process(proc, drain_task, 2.0)
                return False, detail, True
            if status != "started":
                await self._terminate_process(proc, drain_task, 2.0)
                return False, detail, False
            drained = await self.activity.wait_until_drained(
                timeout=drain_timeout, quiet_seconds=1.2, stop_check=lambda: self.should_exit
            )
            if not drained:
                await self._terminate_process(proc, drain_task, 2.0)
                return False, DRAIN_TIMEOUT_DETAIL, False
            if proc.poll() is not None:
                await self._terminate_process(proc, drain_task, 2.0)
                reason = str(signal.get("message") or "").strip()
                return (
                    False,
                    reason or "ngrok 新节点在排空期间提前退出，已保持原线路继续服务。",
                    False,
                )
            old_agent, old_drain = self.agent, self._drain_task
            self._activate_agent(proc, command, drain_task, key)
            activated = True
            await self._terminate_process(old_agent, old_drain, 5.0)
            return True, "", False
        except BaseException:
            # 等待启动或排空被取消/异常打断时，清理尚未激活的新节点，保留旧线路继续服务。
            if not activated:
                try:
                    await self._terminate_process(proc, drain_task, 2.0)
                except Exception:
                    pass
            raise

    async def _rollback_route(
        self, old_key: str, ctx: tuple[int, str, Path, Path, Path | None]
    ) -> bool:
        try:
            rollback_command = self._prepare_route_command(old_key, ctx, pooling=False)
            proc, drain_task, signal = self._start_process(rollback_command)
        except (OSError, SyvrioError, ValueError):
            return False
        activated = False
        try:
            status, _detail = await self._wait_for_started(proc, signal, 20.0)
            if status != "started":
                await self._terminate_process(proc, drain_task, 2.0)
                return False
            self.agent, self.command, self._drain_task = proc, rollback_command, drain_task
            activated = True
            self.started_at = time.monotonic()
            self.route_key = old_key
            self._needs_restart = False
            return True
        except BaseException:
            if not activated:
                try:
                    await self._terminate_process(proc, drain_task, 2.0)
                except Exception:
                    pass
            raise

    async def _switch_fallback(
        self,
        key: str,
        old_key: str,
        ctx: tuple[int, str, Path, Path, Path | None],
        drain_timeout: float,
    ) -> tuple[bool, str]:
        drained = await self.activity.wait_until_drained(
            timeout=drain_timeout, quiet_seconds=1.0, stop_check=lambda: self.should_exit
        )
        if not drained:
            return False, DRAIN_TIMEOUT_DETAIL
        try:
            command = self._prepare_route_command(key, ctx, pooling=False)
        except (OSError, SyvrioError, ValueError) as exc:
            return False, f"写入 ngrok 线路配置失败：{exc}"
        old_agent, old_drain = self.agent, self._drain_task
        self._switching = True
        try:
            await self._terminate_process(old_agent, old_drain, 3.0)
            self.agent = self._drain_task = None
            # 旧进程已停：在真正拉起可用新进程前都保留退避重启能力，避免 on_tick 永久空转。
            self._needs_restart = True
            try:
                proc, drain_task, signal = self._start_process(command)
            except OSError as exc:
                if await self._rollback_route(old_key, ctx):
                    self._needs_restart = False
                return False, f"ngrok 启动失败，请检查 PATH 和执行权限：{exc}"
            cleaned = False
            try:
                status, detail = await self._wait_for_started(proc, signal, 20.0)
                if status == "started":
                    self._activate_agent(proc, command, drain_task, key)
                    cleaned = True
                    self._needs_restart = False
                    return True, ""
                await self._terminate_process(proc, drain_task, 2.0)
                cleaned = True
                if await self._rollback_route(old_key, ctx):
                    self._needs_restart = False
                return False, detail or "ngrok 降级快切失败。"
            except BaseException:
                if not cleaned:
                    try:
                        await self._terminate_process(proc, drain_task, 2.0)
                    except Exception:
                        pass
                raise
        finally:
            self._switching = False

    async def switch_route(
        self, target_key: str, *, drain_timeout: float = 90.0
    ) -> tuple[bool, str]:
        """蓝绿池化热切；旧版 ngrok 不支持池化时自动降级为受控快切。"""
        async with self._switch_lock:
            try:
                key = normalize_route_key(target_key)
            except ValueError as exc:
                return False, str(exc)
            if not key:
                return False, "无效的 ngrok 线路节点。"
            if self.share is None:
                return False, "缺少分享配置，无法切换 ngrok 线路。"
            port, domain = self._resolve_port(), self._resolve_domain()
            policy_path = self._resolve_policy_path()
            policy_dir = self.policy_dir or (policy_path.parent if policy_path else None)
            if port is None or not domain or policy_path is None or policy_dir is None:
                return False, "ngrok 配置不完整，无法切换线路。"
            ctx = (port, domain, policy_path, policy_dir, discover_default_ngrok_config())
            old_key = self.route_key
            if old_key not in current_route_urls():
                old_key = route_key_for_url(old_key) or self._initial_key(
                    self.command, self.share, self.route_controller
                )
            if self.pooling_supported:
                ok, error, unsupported = await self._switch_pooled(key, ctx, drain_timeout)
                if ok:
                    return True, ""
                if not unsupported:
                    return False, error
                self.pooling_supported = False
                if self.route_controller is not None:
                    self.route_controller.pooling_supported = False
            return await self._switch_fallback(key, old_key, ctx, drain_timeout)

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
        stop_event = asyncio.Event()
        controller_task: asyncio.Task | None = None
        try:
            try:
                if owned_policy_dir and self.policy_dir is not None and self.share is not None:
                    write_route_overlay(
                        self.policy_dir,
                        self.route_key,
                        route_url_for_key(self.route_key),
                        base_config=discover_default_ngrok_config(),
                    )
                self._spawn()
            except (OSError, SyvrioError, ValueError) as exc:
                self.failure = f"ngrok 启动失败，请检查 PATH 和执行权限：{exc}"
                return
            if self.route_controller is not None:
                controller_task = asyncio.create_task(self.route_controller.run_loop(stop_event))
            try:
                await super().main_loop()
            finally:
                stop_event.set()
                if controller_task is not None:
                    controller_task.cancel()
                    await asyncio.gather(controller_task, return_exceptions=True)
                if self.route_controller is not None and hasattr(self.route_controller, "aclose"):
                    try:
                        await self.route_controller.aclose()
                    except Exception:
                        pass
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
        if self._switching:
            # 受控快切期间旧 Agent 正在被替换，禁止崩溃检测触发指数退避或重复拉起。
            return False
        agent = self.agent
        if agent is None:
            if not self._needs_restart:
                return False
            code: int | None = None
        elif (code := agent.poll()) is None:
            return False
        sig = self._signals.get(id(agent)) if agent is not None else None
        if sig is not None and not sig["ended"].is_set():
            try:
                await asyncio.wait_for(sig["ended"].wait(), timeout=0.15)
            except asyncio.TimeoutError:
                pass
        if (
            sig is not None
            and sig["pooling_unsupported"].is_set()
            and "--pooling-enabled=true" in self.command
        ):
            # 老版本 ngrok CLI 首次启动即拒绝 --pooling-enabled 时，自动剥离并立即回退重试，不判致命失败。
            self.pooling_supported = False
            if self.route_controller is not None:
                self.route_controller.pooling_supported = False
            self.command = [arg for arg in self.command if arg != "--pooling-enabled=true"]
            await self._cancel_drain(self._drain_task)
            self._drain_task = None
            self._signals.pop(id(agent), None)
            try:
                self._spawn()
            except OSError as exc:
                self.failure = f"ngrok 重启失败，请检查 PATH 和执行权限：{exc}"
                return True
            self._needs_restart = False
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
        if agent is None:
            logging.getLogger("uvicorn.error").warning(
                "ngrok 进程缺失，%.1f 秒后重启（第 %d 次）", delay, self.restarts
            )
        else:
            logging.getLogger("uvicorn.error").warning(
                "ngrok 退出（%s），%.1f 秒后重启（第 %d 次）", code, delay, self.restarts
            )
        if await self._wait_backoff(delay):
            return True
        await self._cancel_drain(self._drain_task)
        self._drain_task = None
        if agent is not None:
            self._signals.pop(id(agent), None)
        try:
            self._spawn()
        except OSError as exc:
            self.failure = f"ngrok 重启失败，请检查 PATH 和执行权限：{exc}"
            return True
        self._needs_restart = False
        return False
