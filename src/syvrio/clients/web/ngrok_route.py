"""ngrok 叠加配置、线路探针解析与防断流热切调度器。"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import os
import re
import stat
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from syvrio.backend.entries.local.contracts import (
    DEFAULT_NGROK_ROUTE_KEY,
    NGROK_ROUTE_CANDIDATES,
    NGROK_ROUTE_URLS,
    SyvrioError,
    WebShareConfig,
    effective_ms,
    normalize_route_key,
    probe_candidates,
    probe_public_health,
    route_url_for_key,
)

# 后台调度器周期与判定阈值。
CHECK_INTERVAL = 900.0
PENDING_POLL_INTERVAL = 10.0
IDLE_WINDOW_SECONDS = 180.0
SWITCH_COOLDOWN = 1800.0
PENALTY_SECONDS = 7200.0
SWITCH_IMPROVE_RATIO = 0.25
SWITCH_IMPROVE_MIN_MS = 120.0
DEGRADED_P50_SECONDS = 1.5
DEGRADED_P90_SECONDS = 2.0
REQUIRED_BAD_RUNS = 2
FAILURE_RATE_GUARD = 0.9

_POLLING_PATHS = frozenset(
    {
        "api/health",
        "api/pending",
        "api/inbox/counts",
        "api/background/status",
        "api/settings/remote",
        "api/update/status",
        "manifest.webmanifest",
        "api/sessions",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class GatewayActivity:
    """追踪经网页网关的在途请求、SSE 流与最后一次真实交互时间。"""

    def __init__(self) -> None:
        now = time.monotonic()
        self.in_flight = 0
        self.active_streams = 0
        self.last_interactive_at = now
        self.last_zero_at = now
        self._idle = asyncio.Event()
        self._idle.set()

    @staticmethod
    def is_polling_path(method: str, path: str) -> bool:
        if (method or "").upper() not in {"GET", "HEAD"}:
            return False
        raw = (path or "").split("?", 1)[0].split("#", 1)[0]
        normalized = raw.strip("/").lower()
        return normalized in _POLLING_PATHS

    def enter(self, method: str, path: str) -> None:
        self.in_flight += 1
        self._idle.clear()
        if not self.is_polling_path(method, path):
            self.last_interactive_at = time.monotonic()

    def mark_stream(self) -> None:
        self.active_streams += 1
        self._idle.clear()

    def leave(self, is_stream: bool = False) -> None:
        now = time.monotonic()
        if is_stream and self.active_streams > 0:
            self.active_streams -= 1
        if self.in_flight > 0:
            self.in_flight -= 1
        if self.in_flight == 0:
            self.last_zero_at = now
        if self.in_flight == 0 and self.active_streams == 0:
            self._idle.set()

    def idle_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.last_interactive_at)

    async def wait_until_drained(
        self,
        *,
        timeout: float = 90.0,
        quiet_seconds: float = 1.2,
        stop_check: Callable[[], bool] | None = None,
    ) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        quiet = max(0.0, quiet_seconds)

        def stopped() -> bool:
            return stop_check is not None and bool(stop_check())

        while True:
            if stopped():
                return False
            if self.in_flight == 0 and self.active_streams == 0:
                quiet_started = time.monotonic()
                while True:
                    if stopped():
                        return False
                    now = time.monotonic()
                    if self.in_flight != 0 or self.active_streams != 0:
                        break
                    elapsed = now - quiet_started
                    if elapsed >= quiet:
                        return True
                    if now >= deadline:
                        return False
                    remaining = min(deadline - now, quiet - elapsed)
                    if remaining <= 0:
                        continue
                    await asyncio.sleep(min(0.05, remaining))
                continue
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                return False
            try:
                await asyncio.wait_for(self._idle.wait(), timeout=min(0.05, remaining))
            except asyncio.TimeoutError:
                pass


def _first_env_path(name: str) -> Path | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    first = raw.split(os.pathsep)[0].strip().strip('"')
    if not first:
        return None
    return Path(first).expanduser()


def discover_default_ngrok_config() -> Path | None:
    """按 ngrok 官方优先级寻找用户现有配置；只读，绝不修改。"""
    explicit = _first_env_path("NGROK_CONFIG")
    if explicit is not None and explicit.is_file():
        return explicit
    home = Path.home()
    candidates: list[Path] = []
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        candidates.append(Path(xdg).expanduser() / "ngrok" / "ngrok.yml")
    candidates.extend(
        [
            home / ".config" / "ngrok" / "ngrok.yml",
            home / "Library" / "Application Support" / "ngrok" / "ngrok.yml",
        ]
    )
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidates.append(Path(local_app_data).expanduser() / "ngrok" / "ngrok.yml")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def detect_ngrok_config_version(path: Path | None) -> str:
    if path is None:
        return "3"
    try:
        content = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "3"
    match = re.search(
        r"(?m)^\s*version\s*:\s*(?:[\"']2[\"']|2)\s*(?:#.*)?$",
        content,
    )
    return "2" if match else "3"


def _ensure_private_directory(directory: Path) -> None:
    getuid = getattr(os, "getuid", None)
    uid = getuid() if getuid is not None else None
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    except FileExistsError:
        info = os.lstat(directory)
        if not stat.S_ISDIR(info.st_mode) or (uid is not None and info.st_uid != uid):
            raise SyvrioError(f"ngrok 策略目录不可信或非当前用户所有：{directory}") from None
    if uid is not None:
        os.chmod(directory, 0o700)


def write_route_overlay(
    directory: Path,
    route_key: str,
    route_url: str,
    *,
    base_config: Path | None = None,
) -> Path:
    """把单节点 connect_url 写入独立叠加配置，不改用户原始 ngrok.yml。"""
    key = normalize_route_key(route_key)
    if not key:
        raise ValueError("route key is required")
    if any(ch in route_url for ch in "\r\n"):
        raise ValueError("route url must be a single line")
    directory = Path(directory)
    _ensure_private_directory(directory)
    config_path = base_config if base_config is not None else discover_default_ngrok_config()
    version = detect_ngrok_config_version(config_path)
    if version == "2":
        content = f'version: "2"\nconnect_url: {route_url}\n'
    else:
        content = f'version: "3"\nagent:\n  connect_url: {route_url}\n'
    path = directory / f"route-{key}.yml"
    if path.is_symlink():
        raise SyvrioError(f"ngrok 线路覆盖文件不能是符号链接：{path}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if getattr(os, "getuid", None) is not None:
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass  # fdopen 接管后可能已关闭句柄。
        raise
    return path


def build_ngrok_command(
    port: int,
    domain: str,
    policy_path: Path,
    *,
    route_overlay: Path | None = None,
    base_config: Path | None = None,
    pooling: bool = True,
    json_log: bool = True,
) -> list[str]:
    command = [
        "ngrok",
        "http",
        f"http://127.0.0.1:{port}",
        "--url",
        f"https://{domain}",
        "--traffic-policy-file",
        str(policy_path),
        "--inspect=false",
    ]
    if pooling:
        command.append("--pooling-enabled=true")
    if json_log:
        command += ["--log=stdout", "--log-format=json"]
    if route_overlay is not None:
        if base_config is not None:
            command += ["--config", str(base_config)]
        command += ["--config", str(route_overlay)]
    return command


def _classify_log_text(text: str) -> str:
    lower = text.lower()
    if "started tunnel" in lower:
        return "started"
    if "err_ngrok_108" in lower or "unknown flag" in lower or "pooling-enabled" in lower:
        return "pooling_unsupported"
    if "session closed" in lower:
        return "session_closed"
    if "reconnecting" in lower:
        return "reconnecting"
    return ""


def parse_ngrok_log_line(line: str) -> dict | None:
    """安全解析单行 JSON 日志并标注可识别的生命周期事件。"""
    text = (line or "").strip()
    if not text or not text.startswith("{"):
        return None
    try:
        parsed: Any = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    try:
        haystack = json.dumps(parsed, ensure_ascii=False)
    except (TypeError, ValueError):
        haystack = str(parsed)
    result = dict(parsed)
    result["event"] = _classify_log_text(haystack)
    return result


def _score_effective_ms(score: dict | None) -> float | None:
    if not isinstance(score, dict):
        return None
    value = score.get("effective_ms")
    if value is None:
        p50 = score.get("p50_ms")
        if p50 is not None:
            try:
                value = effective_ms(float(p50), float(score.get("failure_rate", 0.0)))
            except (TypeError, ValueError):
                value = None
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _all_candidates_dead(scores: list[dict]) -> bool:
    if not scores:
        return True
    for score in scores:
        try:
            failure = float(score.get("failure_rate", 1.0))
        except (TypeError, ValueError):
            failure = 1.0
        if score.get("reachable") and failure < FAILURE_RATE_GUARD:
            return False
    return True


class _ModuleConstant:
    """让调度器常量既可通过类/实例读取，也可被模块级或实例级测试补丁覆盖。"""

    def __init__(self, name: str) -> None:
        self._name = name

    def __get__(self, instance: object | None, owner: type | None = None) -> Any:
        if instance is not None and self._name in getattr(instance, "__dict__", {}):
            return instance.__dict__[self._name]
        return globals()[self._name]


class NgrokRouteController:
    """后台线路健康探针与空闲窗口热切调度器。"""

    CHECK_INTERVAL = _ModuleConstant("CHECK_INTERVAL")
    PENDING_POLL_INTERVAL = _ModuleConstant("PENDING_POLL_INTERVAL")
    IDLE_WINDOW_SECONDS = _ModuleConstant("IDLE_WINDOW_SECONDS")
    SWITCH_COOLDOWN = _ModuleConstant("SWITCH_COOLDOWN")
    PENALTY_SECONDS = _ModuleConstant("PENALTY_SECONDS")
    SWITCH_IMPROVE_RATIO = _ModuleConstant("SWITCH_IMPROVE_RATIO")
    SWITCH_IMPROVE_MIN_MS = _ModuleConstant("SWITCH_IMPROVE_MIN_MS")
    DEGRADED_P50_SECONDS = _ModuleConstant("DEGRADED_P50_SECONDS")
    DEGRADED_P90_SECONDS = _ModuleConstant("DEGRADED_P90_SECONDS")
    REQUIRED_BAD_RUNS = _ModuleConstant("REQUIRED_BAD_RUNS")

    def __init__(
        self,
        share: WebShareConfig,
        activity: GatewayActivity,
        switch_fn: Callable[[str], Awaitable[tuple[bool, str]]],
        is_busy_fn: Callable[[], bool | Awaitable[bool]] | None = None,
    ) -> None:
        self.share = share
        self.activity = activity
        self.switch_fn = switch_fn
        self.is_busy_fn = is_busy_fn
        try:
            preferred = normalize_route_key(getattr(share, "preferred_route", ""))
        except ValueError:
            preferred = ""
        self._auto_route = bool(getattr(share, "auto_route", False))
        self._preferred_route = preferred
        self.current_key = preferred or DEFAULT_NGROK_ROUTE_KEY
        self.current_url = route_url_for_key(self.current_key)
        self.pending_target_key = ""
        self.pooling_supported = True
        self.last_health: dict | None = None
        self.last_scores: list[dict] = []
        self.last_scores_at: str | None = None
        self.last_switch_at: str | None = None
        self.penalties: dict[str, float] = {}
        self.bad_runs = 0
        self.last_error = ""
        self.state = "idle"
        self._cooldown_until = 0.0
        self._wakeup = asyncio.Event()
        self._switch_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()

    def _sync_pooling(self) -> bool:
        owner = getattr(self.switch_fn, "__self__", None)
        if owner is not None and hasattr(owner, "pooling_supported"):
            try:
                self.pooling_supported = bool(owner.pooling_supported)
            except Exception:
                pass
        return self.pooling_supported

    def _prune_penalties(self, now: float | None = None) -> None:
        current = time.monotonic() if now is None else now
        for key, until in list(self.penalties.items()):
            if until <= current:
                self.penalties.pop(key, None)

    def _scores_snapshot(self, now_mono: float) -> list[dict]:
        scores: list[dict] = []
        wall_now = datetime.now(timezone.utc)
        for item in self.last_scores:
            if not isinstance(item, dict):
                continue
            copy = dict(item)
            key = str(copy.get("key") or "")
            until = self.penalties.get(key)
            remaining = (until - now_mono) if until is not None else 0.0
            if remaining > 0:
                copy["penalized_until"] = (wall_now + timedelta(seconds=remaining)).isoformat()
            else:
                copy["penalized_until"] = None
            scores.append(copy)
        return scores

    def snapshot(self, persisted: dict | None = None) -> dict:
        now_mono = time.monotonic()
        base = dict(persisted) if isinstance(persisted, dict) else {}
        domain = (getattr(self.share, "domain", "") or str(base.get("domain") or "")).strip()
        configured = base.get("configured")
        if configured is None:
            configured = bool(domain and getattr(self.share, "github_user_id", ""))
        candidates = base.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            candidates = [{"key": key, "url": url} for key, url in NGROK_ROUTE_CANDIDATES]
        state = self.state
        cooldown_remaining = 0
        if self._cooldown_until > now_mono:
            cooldown_remaining = max(1, int(math.ceil(self._cooldown_until - now_mono)))
        elif state == "cooldown" and self._cooldown_until:
            state = "idle"
        pooling = self._sync_pooling()
        runtime = {
            "state": state,
            "current_key": self.current_key,
            "current_url": self.current_url,
            "pending_target_key": self.pending_target_key,
            "pooling_supported": pooling,
            "active_streams": self.activity.active_streams,
            "in_flight": self.activity.in_flight,
            "last_health": dict(self.last_health) if isinstance(self.last_health, dict) else None,
            "last_scores_at": self.last_scores_at,
            "last_switch_at": self.last_switch_at,
            "cooldown_remaining_s": cooldown_remaining,
            "last_error": self.last_error,
        }
        base.update(
            {
                "configured": bool(configured),
                "domain": domain,
                "ngrok_installed": bool(base.get("ngrok_installed", True)),
                "ngrok_token_configured": bool(base.get("ngrok_token_configured", True)),
                "share_active": True,
                "auto_route": self._auto_route,
                "preferred_route": self._preferred_route,
                "candidates": candidates,
                "scores": self._scores_snapshot(now_mono),
                "scores_at": self.last_scores_at,
                "runtime": runtime,
            }
        )
        return base

    def _settle_state(self) -> None:
        if time.monotonic() < self._cooldown_until:
            self.state = "cooldown"
        elif self.state != "pending_idle" or not self.pending_target_key:
            self.state = "idle"

    def _schedule_switch(self, target_key: str) -> asyncio.Task:
        task = asyncio.create_task(self._switch_to(target_key))
        self._tasks.add(task)

        def done(finished: asyncio.Task) -> None:
            self._tasks.discard(finished)
            try:
                finished.exception()
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        task.add_done_callback(done)
        return task

    async def apply_settings(self, auto_route: bool, preferred_route: str) -> dict:
        try:
            normalized = normalize_route_key(preferred_route)
        except ValueError:
            normalized = ""
        self._auto_route = bool(auto_route)
        self._preferred_route = normalized
        try:
            self.share.auto_route = bool(auto_route)
            self.share.preferred_route = normalized
        except Exception:
            pass
        if normalized:
            if self.state == "pending_idle":
                self.pending_target_key = ""
                self._settle_state()
            if normalized != self.current_key:
                self._schedule_switch(normalized)
                await asyncio.sleep(0)
        elif not self._auto_route and self.state == "pending_idle":
            self.pending_target_key = ""
            self._settle_state()
        self._wakeup.set()
        return self.snapshot()

    async def _switch_to(self, target_key: str) -> bool:
        try:
            normalized = normalize_route_key(target_key)
        except ValueError:
            normalized = ""
        if not normalized:
            self.last_error = "无效的 ngrok 线路节点。"
            return False
        async with self._switch_lock:
            if normalized == self.current_key:
                self.pending_target_key = ""
                self._settle_state()
                return True
            self.state = "switching"
            self.last_error = ""
            ok = False
            error = ""
            try:
                outcome = self.switch_fn(normalized)
                if inspect.isawaitable(outcome):
                    outcome = await outcome
                ok, error = outcome
                ok = bool(ok)
            except Exception as exc:
                ok = False
                error = str(exc)
            if ok:
                self.current_key = normalized
                self.current_url = route_url_for_key(normalized)
                self.last_switch_at = _utc_now_iso()
                self._cooldown_until = time.monotonic() + self.SWITCH_COOLDOWN
                self.state = "cooldown"
                self.pending_target_key = ""
                self.last_error = ""
                self.bad_runs = 0
                self.penalties.pop(normalized, None)
                self._sync_pooling()
                return True
            self.last_error = str(error or "ngrok 线路热切失败。")
            self.penalties[normalized] = time.monotonic() + self.PENALTY_SECONDS
            self.pending_target_key = ""
            self._settle_state()
            return False

    def _improvement_sufficient(self, current: dict | None, candidate: dict) -> bool:
        if not candidate.get("reachable"):
            return False
        candidate_eff = _score_effective_ms(candidate)
        if candidate_eff is None:
            return False
        if current is None or not current.get("reachable"):
            return True
        current_eff = _score_effective_ms(current)
        if current_eff is None:
            return True
        absolute = current_eff - candidate_eff
        relative = absolute / current_eff if current_eff > 0 else 0.0
        try:
            current_fail = float(current.get("failure_rate", 0.0))
            candidate_fail = float(candidate.get("failure_rate", 0.0))
        except (TypeError, ValueError):
            current_fail = candidate_fail = 0.0
        failure_drop = current_fail - candidate_fail
        return relative >= self.SWITCH_IMPROVE_RATIO and (
            absolute >= self.SWITCH_IMPROVE_MIN_MS or failure_drop >= 0.2
        )

    def _choose_target(self, scores: list[dict], *, allow_cooldown_bypass: bool = False) -> str:
        now = time.monotonic()
        if not allow_cooldown_bypass and now < self._cooldown_until:
            return ""
        if _all_candidates_dead(scores):
            return ""
        self._prune_penalties(now)
        current = next((item for item in scores if item.get("key") == self.current_key), None)
        options: list[dict] = []
        for item in scores:
            key = str(item.get("key") or "")
            if key not in NGROK_ROUTE_URLS or key == self.current_key:
                continue
            if not item.get("reachable"):
                continue
            try:
                failure = float(item.get("failure_rate", 1.0))
            except (TypeError, ValueError):
                failure = 1.0
            if failure >= FAILURE_RATE_GUARD:
                continue
            if self.penalties.get(key, 0.0) > now:
                continue
            if self._improvement_sufficient(current, item):
                options.append(item)
        if not options:
            return ""

        def rank(item: dict) -> tuple[float, float, float]:
            eff = _score_effective_ms(item)
            try:
                p90 = float(item.get("p90_ms") if item.get("p90_ms") is not None else 99999)
                fail = float(item.get("failure_rate", 1.0))
            except (TypeError, ValueError):
                p90, fail = 99999.0, 1.0
            return (eff if eff is not None else 99999.0, p90, fail)

        return str(min(options, key=rank).get("key") or "")

    async def _is_interacting(self) -> bool:
        if self.activity.active_streams > 0 or self.activity.in_flight > 0:
            return True
        if self.activity.idle_seconds() < self.IDLE_WINDOW_SECONDS:
            return True
        if self.is_busy_fn is not None:
            try:
                busy = self.is_busy_fn()
                if inspect.isawaitable(busy):
                    busy = await busy
                return bool(busy)
            except Exception:
                return False
        return False

    async def probe_now(self, *, switch: bool = False) -> dict:
        previous_state = self.state
        if previous_state != "switching":
            self.state = "probing"
        domain = (getattr(self.share, "domain", "") or "").strip()
        jobs: list[Awaitable[Any]] = [probe_candidates()]
        if domain:
            jobs.append(probe_public_health(domain, count=3))
        try:
            results = await asyncio.gather(*jobs)
        except Exception as exc:
            self.last_error = str(exc)
            if previous_state == "pending_idle" and self.pending_target_key:
                self.state = "pending_idle"
            else:
                self._settle_state()
            return self.snapshot()
        raw_scores = results[0] if results else []
        scores = [dict(item) for item in raw_scores if isinstance(item, dict)]
        self.last_scores = scores
        self.last_scores_at = _utc_now_iso()
        if len(results) > 1 and isinstance(results[1], dict):
            self.last_health = dict(results[1])
        self._sync_pooling()
        switched = False
        if switch:
            target = self._choose_target(scores, allow_cooldown_bypass=True)
            if target:
                switched = await self._switch_to(target)
        if not switched:
            if previous_state == "pending_idle" and self.pending_target_key:
                self.state = "pending_idle"
            else:
                self._settle_state()
        return self.snapshot()

    async def _wait_event_or_stop(self, stop_event: asyncio.Event, timeout: float | None) -> str:
        if stop_event.is_set():
            return "stop"
        if self._wakeup.is_set():
            self._wakeup.clear()
            return "wake"
        if timeout is not None and timeout <= 0:
            return "timeout"
        wake_task = asyncio.create_task(self._wakeup.wait())
        stop_task = asyncio.create_task(stop_event.wait())
        try:
            done, _ = await asyncio.wait(
                {wake_task, stop_task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (wake_task, stop_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(wake_task, stop_task, return_exceptions=True)
        if stop_event.is_set() or stop_task in done:
            return "stop"
        if wake_task in done:
            if self._wakeup.is_set():
                self._wakeup.clear()
            return "wake"
        return "timeout"

    async def _periodic_check(self) -> None:
        self._prune_penalties()
        domain = (getattr(self.share, "domain", "") or "").strip()
        health: dict | None = None
        if domain:
            try:
                raw = await probe_public_health(domain, count=3)
                if isinstance(raw, dict):
                    health = dict(raw)
            except Exception as exc:
                self.last_error = str(exc)
        full_failure = False
        if health is not None:
            self.last_health = health
            ok = bool(health.get("ok"))
            try:
                p50 = float(health.get("p50_s") or 0.0)
                p90 = float(health.get("p90_s") or 0.0)
                probes = int(health.get("probes") or 0)
                failures = int(health.get("failures") or 0)
            except (TypeError, ValueError):
                p50, p90, probes, failures = 0.0, 0.0, 0, 0
            healthy = ok and p50 <= self.DEGRADED_P50_SECONDS and p90 <= self.DEGRADED_P90_SECONDS
            full_failure = probes > 0 and failures >= probes
            if healthy:
                self.bad_runs = 0
                if self.state in {"probing", "pending_idle"}:
                    self.pending_target_key = ""
                    self._settle_state()
                return
            self.bad_runs += 1
        else:
            self.bad_runs += 1
        if not full_failure and self.bad_runs < self.REQUIRED_BAD_RUNS:
            self._settle_state()
            return
        previous_state = self.state
        self.state = "probing"
        try:
            raw_scores = await probe_candidates()
            scores = [dict(item) for item in raw_scores if isinstance(item, dict)]
        except Exception as exc:
            self.last_error = str(exc)
            if previous_state == "pending_idle" and self.pending_target_key:
                self.state = "pending_idle"
            else:
                self._settle_state()
            return
        self.last_scores = scores
        self.last_scores_at = _utc_now_iso()
        if _all_candidates_dead(scores):
            # 本机断网或全部节点不可达：绝不切换、绝不重启当前隧道。
            self.pending_target_key = ""
            self.state = "idle"
            self._settle_state()
            return
        target = self._choose_target(scores)
        if not target:
            if previous_state == "pending_idle" and self.pending_target_key:
                self.state = "pending_idle"
            else:
                self._settle_state()
            return
        if full_failure:
            await self._switch_to(target)
            return
        if await self._is_interacting():
            self.pending_target_key = target
            self.state = "pending_idle"
            return
        await self._switch_to(target)

    async def run_loop(self, stop_event: asyncio.Event) -> None:
        next_check = time.monotonic() + self.CHECK_INTERVAL
        while not stop_event.is_set():
            if not self._auto_route:
                await self._wait_event_or_stop(stop_event, None)
                continue
            if self.pending_target_key:
                if self.state != "pending_idle":
                    self.state = "pending_idle"
                await self._wait_event_or_stop(stop_event, self.PENDING_POLL_INTERVAL)
                if stop_event.is_set():
                    break
                if (
                    self.pending_target_key
                    and self.activity.active_streams == 0
                    and self.activity.idle_seconds() >= self.IDLE_WINDOW_SECONDS
                ):
                    await self._switch_to(self.pending_target_key)
                continue
            now = time.monotonic()
            if now < next_check:
                await self._wait_event_or_stop(stop_event, next_check - now)
                continue
            await self._periodic_check()
            next_check = time.monotonic() + self.CHECK_INTERVAL

    async def aclose(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
