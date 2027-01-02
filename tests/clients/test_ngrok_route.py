"""ngrok 线路叠加、网关活动追踪、蓝绿热切与远程设置拦截测试。"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from syvrio.backend.entries.local.contracts import (
    NGROK_ROUTE_CANDIDATES,
    NGROK_ROUTE_URLS,
    WebShareConfig,
)
from syvrio.clients.web import gateway as gateway_module
from syvrio.clients.web import ngrok_route, share
from syvrio.clients.web.ngrok_route import (
    GatewayActivity,
    NgrokRouteController,
    build_ngrok_command,
    parse_ngrok_log_line,
    write_route_overlay,
)

pytestmark = pytest.mark.web


class _FakeStdout:
    def __init__(self, lines: list[str]) -> None:
        self._lines = list(lines)
        self._index = 0
        self.closed = False

    def readline(self) -> str:
        if self._index < len(self._lines):
            line = self._lines[self._index]
            self._index += 1
            return line
        return ""

    def close(self) -> None:
        self.closed = True


class _FakeProcess:
    def __init__(self, lines: list[str] | None = None, returncode: int | None = None) -> None:
        self.stdout = _FakeStdout(lines or [])
        self._returncode = returncode
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True
        self._returncode = 0
        self.stdout.close()

    def kill(self) -> None:
        self.killed = True
        self._returncode = -9
        self.stdout.close()

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode if self._returncode is not None else 0


def _make_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    share_config: WebShareConfig,
    *,
    activity: GatewayActivity | None = None,
    route_controller: NgrokRouteController | None = None,
) -> tuple[share._SharedServer, list[list[str]]]:
    commands: list[list[str]] = []

    def fake_popen(command: list[str], *args, **kwargs):
        commands.append(list(command))
        if len(commands) == 1:
            return _FakeProcess()
        raise AssertionError("unexpected spawn")

    monkeypatch.setattr(share.subprocess, "Popen", fake_popen)
    policy_dir = tmp_path / "policy"
    policy_dir.mkdir(mode=0o700)
    policy_path = policy_dir / "policy.json"
    policy_path.write_text("{}", encoding="utf-8")
    command = build_ngrok_command(
        9876,
        share_config.domain,
        policy_path,
        route_overlay=policy_dir / "route-ap.yml",
        pooling=True,
        json_log=True,
    )
    server = share._SharedServer(
        uvicorn.Config(FastAPI(), host="127.0.0.1", port=0, lifespan="off"),
        command,
        policy={"on_http_request": []},
        policy_dir=policy_dir,
        share=share_config,
        port=9876,
        activity=activity or GatewayActivity(),
        route_controller=route_controller,
    )
    return server, commands


async def test_gateway_activity_tracks_requests_streams_and_polling():
    activity = GatewayActivity()
    activity.last_interactive_at = time.monotonic() - 100.0

    activity.enter("GET", "api/pending?limit=1")
    assert activity.in_flight == 1
    activity.leave()
    assert activity.in_flight == 0
    assert activity.idle_seconds() >= 99.0

    activity.enter("POST", "api/pending")
    assert activity.in_flight == 1
    assert activity.idle_seconds() < 1.0
    activity.leave()
    assert activity.in_flight == 0
    assert activity.last_zero_at <= time.monotonic()

    activity.enter("GET", "api/chat/stream")
    activity.mark_stream()
    assert activity.in_flight == 1 and activity.active_streams == 1
    activity.leave(is_stream=True)
    assert activity.in_flight == 0 and activity.active_streams == 0


async def test_wait_until_drained_waits_for_stream_close_and_quiet_window():
    activity = GatewayActivity()

    async def close_stream_soon() -> None:
        await asyncio.sleep(0.03)
        activity.leave(is_stream=True)

    activity.enter("GET", "api/chat/stream")
    activity.mark_stream()
    closer = asyncio.create_task(close_stream_soon())
    started = time.monotonic()
    assert await activity.wait_until_drained(timeout=1.0, quiet_seconds=0.05) is True
    assert time.monotonic() - started >= 0.07
    await closer

    activity.enter("GET", "api/messages")
    assert await activity.wait_until_drained(timeout=0.05, quiet_seconds=0.01) is False
    assert (
        await activity.wait_until_drained(timeout=1.0, quiet_seconds=0.01, stop_check=lambda: True)
        is False
    )
    activity.leave()


def test_write_route_overlay_preserves_base_and_adapts_versions(tmp_path):
    v2 = tmp_path / "ngrok-v2.yml"
    base_v2 = 'version: "2"\nauthtoken: secret\n'
    v2.write_text(base_v2, encoding="utf-8")
    private = tmp_path / "private"
    overlay = write_route_overlay(private, "jp", NGROK_ROUTE_URLS["jp"], base_config=v2)
    assert overlay == private / "route-jp.yml"
    assert overlay.read_text(encoding="utf-8") == (
        f'version: "2"\nconnect_url: {NGROK_ROUTE_URLS["jp"]}\n'
    )
    assert v2.read_text(encoding="utf-8") == base_v2
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(private).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(overlay).st_mode) == 0o600

    v3 = tmp_path / "ngrok-v3.yml"
    v3.write_text("version: 3\nauthtoken: secret\n", encoding="utf-8")
    overlay_v3 = write_route_overlay(private, "au", NGROK_ROUTE_URLS["au"], base_config=v3)
    assert overlay_v3.read_text(encoding="utf-8") == (
        f'version: "3"\nagent:\n  connect_url: {NGROK_ROUTE_URLS["au"]}\n'
    )


def test_build_command_and_parse_ngrok_log_lines(tmp_path):
    policy = tmp_path / "policy.json"
    overlay = tmp_path / "route-jp.yml"
    base = tmp_path / "ngrok.yml"
    command = build_ngrok_command(
        9876,
        "demo.example",
        policy,
        route_overlay=overlay,
        base_config=base,
        pooling=True,
        json_log=True,
    )
    assert command[:5] == [
        "ngrok",
        "http",
        "http://127.0.0.1:9876",
        "--url",
        "https://demo.example",
    ]
    assert command[command.index("--traffic-policy-file") + 1] == str(policy)
    assert "--inspect=false" in command
    assert "--pooling-enabled=true" in command
    assert "--log=stdout" in command and "--log-format=json" in command
    config_positions = [index for index, item in enumerate(command) if item == "--config"]
    assert command[config_positions[0] + 1] == str(base)
    assert command[config_positions[1] + 1] == str(overlay)

    only_overlay = build_ngrok_command(
        9876, "demo.example", policy, route_overlay=overlay, pooling=False, json_log=False
    )
    assert "--pooling-enabled=true" not in only_overlay
    assert only_overlay.count("--config") == 1

    started = parse_ngrok_log_line('{"msg":"started tunnel"}')
    assert started is not None and started["event"] == "started"
    unsupported = parse_ngrok_log_line('{"err":"ERR_NGROK_108"}')
    assert unsupported is not None and unsupported["event"] == "pooling_unsupported"
    assert parse_ngrok_log_line("plain log") is None


async def test_blue_green_pooled_switch_drains_before_retiring_old_agent(monkeypatch, tmp_path):
    share_config = WebShareConfig("demo.example", "123", True, "ap")
    activity = GatewayActivity()
    server, commands = _make_server(monkeypatch, tmp_path, share_config, activity=activity)
    server._spawn()
    old_agent = server.agent
    assert isinstance(old_agent, _FakeProcess)
    old_command = list(server.command)

    new_agent = _FakeProcess(lines=['{"msg":"started tunnel"}\n'])

    def fake_popen(command: list[str], *args, **kwargs):
        commands.append(list(command))
        return new_agent

    monkeypatch.setattr(share.subprocess, "Popen", fake_popen)
    activity.enter("GET", "api/chat/stream")
    activity.mark_stream()
    task = asyncio.create_task(server.switch_route("jp"))
    await asyncio.sleep(0.25)
    assert old_agent.terminated is False
    assert server.agent is old_agent
    assert server.command == old_command

    activity.leave(is_stream=True)
    try:
        ok, error = await asyncio.wait_for(task, timeout=4.0)
        assert ok is True and error == ""
        assert server.agent is new_agent
        assert old_agent.terminated is True
        assert server.restarts == 0
        assert server.route_key == "jp"
        assert "--pooling-enabled=true" in server.command
        assert any(str(item).endswith("route-jp.yml") for item in server.command)
        assert activity.in_flight == 0 and activity.active_streams == 0
    finally:
        await server._stop_agent()


async def test_failed_new_agent_keeps_old_agent_and_penalizes_target(monkeypatch, tmp_path):
    share_config = WebShareConfig("demo.example", "123", True, "ap")
    activity = GatewayActivity()
    server, commands = _make_server(monkeypatch, tmp_path, share_config, activity=activity)
    server._spawn()
    old_agent = server.agent
    controller = NgrokRouteController(share_config, activity, server.switch_route)
    server.route_controller = controller

    failed_agent = _FakeProcess(
        lines=['{"lvl":"error","msg":"authentication failed"}\n'], returncode=1
    )

    def fake_popen(command: list[str], *args, **kwargs):
        commands.append(list(command))
        return failed_agent

    monkeypatch.setattr(share.subprocess, "Popen", fake_popen)
    switched = await controller._switch_to("jp")
    assert switched is False
    assert old_agent.terminated is False
    assert server.agent is old_agent
    assert controller.current_key == "ap"
    assert "jp" in controller.penalties
    assert controller.penalties["jp"] - time.monotonic() > 7000.0
    assert controller.last_error

    def no_switch(command: list[str], *args, **kwargs):
        raise AssertionError("penalized route must not be retried or respawned")

    monkeypatch.setattr(share.subprocess, "Popen", no_switch)
    scores = [
        {
            "key": "ap",
            "url": NGROK_ROUTE_URLS["ap"],
            "reachable": True,
            "effective_ms": 1000.0,
            "failure_rate": 0.0,
        },
        {
            "key": "jp",
            "url": NGROK_ROUTE_URLS["jp"],
            "reachable": True,
            "effective_ms": 300.0,
            "failure_rate": 0.0,
        },
        {
            "key": "au",
            "url": NGROK_ROUTE_URLS["au"],
            "reachable": True,
            "effective_ms": 950.0,
            "failure_rate": 0.0,
        },
    ]
    assert controller._choose_target(scores) == ""


async def test_pooling_unsupported_falls_back_to_zero_backoff_cutover(monkeypatch, tmp_path):
    share_config = WebShareConfig("demo.example", "123", True, "ap")
    activity = GatewayActivity()
    server, commands = _make_server(monkeypatch, tmp_path, share_config, activity=activity)
    server._spawn()
    old_agent = server.agent
    controller = NgrokRouteController(share_config, activity, server.switch_route)
    server.route_controller = controller

    unsupported_agent = _FakeProcess(lines=['{"err":"ERR_NGROK_108"}\n'])
    fallback_agent = _FakeProcess(lines=['{"msg":"started tunnel"}\n'])
    scheduled = [unsupported_agent, fallback_agent]

    def fake_popen(command: list[str], *args, **kwargs):
        commands.append(list(command))
        return scheduled.pop(0)

    monkeypatch.setattr(share.subprocess, "Popen", fake_popen)
    try:
        ok, error = await asyncio.wait_for(server.switch_route("jp"), timeout=4.0)
        assert ok is True and error == ""
        assert server.pooling_supported is False
        assert controller.pooling_supported is False
        assert unsupported_agent.terminated is True
        assert old_agent.terminated is True
        assert server.agent is fallback_agent
        assert server.restarts == 0
        assert "--pooling-enabled=true" not in server.command
        assert any(str(item).endswith("route-jp.yml") for item in server.command)
    finally:
        await server._stop_agent()


async def test_controller_never_switches_when_all_candidates_unreachable(monkeypatch):
    calls: list[str] = []

    async def fake_switch(key: str) -> tuple[bool, str]:
        calls.append(key)
        return True, ""

    async def fake_health(domain: str, count: int = 3) -> dict:
        return {
            "ok": False,
            "probes": 3,
            "failures": 3,
            "p50_s": 9.0,
            "p90_s": 9.0,
        }

    async def fake_probe() -> list[dict]:
        return [
            {
                "key": key,
                "url": url,
                "reachable": False,
                "p50_ms": None,
                "p90_ms": None,
                "effective_ms": None,
                "failure_rate": 1.0,
            }
            for key, url in NGROK_ROUTE_CANDIDATES
        ]

    monkeypatch.setattr(ngrok_route, "probe_public_health", fake_health)
    monkeypatch.setattr(ngrok_route, "probe_candidates", fake_probe)
    share_config = WebShareConfig("demo.example", "123", True, "ap")
    activity = GatewayActivity()
    controller = NgrokRouteController(share_config, activity, fake_switch)
    await controller._periodic_check()
    assert calls == []
    assert controller.current_key == "ap"
    assert controller.pending_target_key == ""
    assert controller.state == "idle"


async def test_controller_respects_improvement_thresholds_and_soft_pending(monkeypatch):
    calls: list[str] = []

    async def fake_switch(key: str) -> tuple[bool, str]:
        calls.append(key)
        return True, ""

    async def fake_health(domain: str, count: int = 3) -> dict:
        return {
            "ok": False,
            "probes": 3,
            "failures": 1,
            "p50_s": 2.5,
            "p90_s": 3.0,
        }

    scores_insufficient = [
        {
            "key": "ap",
            "url": NGROK_ROUTE_URLS["ap"],
            "reachable": True,
            "effective_ms": 1000.0,
            "p90_ms": 1100.0,
            "failure_rate": 0.0,
        },
        {
            "key": "jp",
            "url": NGROK_ROUTE_URLS["jp"],
            "reachable": True,
            "effective_ms": 930.0,
            "p90_ms": 900.0,
            "failure_rate": 0.0,
        },
        {
            "key": "au",
            "url": NGROK_ROUTE_URLS["au"],
            "reachable": True,
            "effective_ms": 920.0,
            "p90_ms": 900.0,
            "failure_rate": 0.0,
        },
    ]
    share_config = WebShareConfig("demo.example", "123", True, "ap")
    activity = GatewayActivity()
    controller = NgrokRouteController(share_config, activity, fake_switch)
    # 相对改善不足 15%：1000ms -> 930ms 只快 7%，即使绝对值超过 40ms 也不切。
    assert controller._choose_target(scores_insufficient) == ""
    # 绝对改善不足 40ms：200ms -> 170ms 相对刚好 15%，但只快 30ms。
    assert (
        controller._choose_target(
            [
                {
                    "key": "ap",
                    "url": NGROK_ROUTE_URLS["ap"],
                    "reachable": True,
                    "effective_ms": 200.0,
                    "failure_rate": 0.0,
                },
                {
                    "key": "jp",
                    "url": NGROK_ROUTE_URLS["jp"],
                    "reachable": True,
                    "effective_ms": 170.0,
                    "failure_rate": 0.0,
                },
            ]
        )
        == ""
    )
    # 比例与绝对值都达标：200ms -> 150ms 快 25%、50ms。
    assert (
        controller._choose_target(
            [
                {
                    "key": "ap",
                    "url": NGROK_ROUTE_URLS["ap"],
                    "reachable": True,
                    "effective_ms": 200.0,
                    "failure_rate": 0.0,
                },
                {
                    "key": "jp",
                    "url": NGROK_ROUTE_URLS["jp"],
                    "reachable": True,
                    "effective_ms": 150.0,
                    "failure_rate": 0.0,
                },
            ]
        )
        == "jp"
    )
    # 手动切换不受自动门槛限制：只要比当前线路快就切。
    assert controller._choose_target(scores_insufficient, require_improvement=False) == "au"

    async def fake_probe_insufficient() -> list[dict]:
        return scores_insufficient

    monkeypatch.setattr(ngrok_route, "probe_public_health", fake_health)
    monkeypatch.setattr(ngrok_route, "probe_candidates", fake_probe_insufficient)
    controller.bad_runs = controller.REQUIRED_BAD_RUNS - 1
    await controller._periodic_check()
    assert calls == []

    async def fake_probe_improved() -> list[dict]:
        return [
            {
                "key": "ap",
                "url": NGROK_ROUTE_URLS["ap"],
                "reachable": True,
                "effective_ms": 1000.0,
                "p90_ms": 1100.0,
                "failure_rate": 0.0,
            },
            {
                "key": "jp",
                "url": NGROK_ROUTE_URLS["jp"],
                "reachable": True,
                "effective_ms": 600.0,
                "p90_ms": 700.0,
                "failure_rate": 0.0,
            },
            {
                "key": "au",
                "url": NGROK_ROUTE_URLS["au"],
                "reachable": True,
                "effective_ms": 950.0,
                "p90_ms": 1000.0,
                "failure_rate": 0.0,
            },
        ]

    monkeypatch.setattr(ngrok_route, "probe_candidates", fake_probe_improved)
    controller.bad_runs = controller.REQUIRED_BAD_RUNS - 1
    await controller._periodic_check()
    assert controller.state == "pending_idle"
    assert controller.pending_target_key == "jp"
    assert calls == []

    monkeypatch.setattr(ngrok_route, "PENDING_POLL_INTERVAL", 0.01)
    stop = asyncio.Event()
    loop_task = asyncio.create_task(controller.run_loop(stop))
    try:
        await asyncio.sleep(0.05)
        assert calls == []
        activity.last_interactive_at = time.monotonic() - 200.0
        for _ in range(50):
            if calls:
                break
            await asyncio.sleep(0.01)
        assert calls == ["jp"]
        assert controller.current_key == "jp"
    finally:
        stop.set()
        await asyncio.gather(loop_task, return_exceptions=True)


def _score(key: str, effective_ms: float) -> dict:
    return {
        "key": key,
        "url": NGROK_ROUTE_URLS[key],
        "reachable": True,
        "effective_ms": effective_ms,
        "p90_ms": effective_ms * 1.1,
        "failure_rate": 0.0,
    }


async def _fake_healthy(domain: str, count: int = 3) -> dict:
    return {"ok": True, "probes": 3, "failures": 0, "p50_s": 0.2, "p90_s": 0.3}


async def test_manual_switch_switches_when_faster_and_reports_outcome(monkeypatch):
    """手动切换只要求比当前线路快，并如实返回结果。"""
    calls: list[str] = []
    verdicts: list[tuple[bool, str]] = []
    scores: list[dict] = []

    async def fake_switch(key: str) -> tuple[bool, str]:
        calls.append(key)
        return verdicts.pop(0) if verdicts else (True, "")

    async def fake_probe() -> list[dict]:
        return list(scores)

    monkeypatch.setattr(ngrok_route, "probe_public_health", _fake_healthy)
    monkeypatch.setattr(ngrok_route, "probe_candidates", fake_probe)
    controller = NgrokRouteController(
        WebShareConfig("demo.example", "123", False, "ap"), GatewayActivity(), fake_switch
    )
    # ap 210.9ms -> jp 118.6ms：快 44% 但只快 92ms，过不了自动门槛，手动应当切过去。
    scores[:] = [_score("ap", 210.9), _score("jp", 118.6)]
    result = await controller.probe_now(switch=True)
    assert calls == ["jp"]
    assert result["probe_outcome"]["outcome"] == "switched"
    assert "probe_outcome" not in await controller.probe_now()

    # 当前线路已是最优：不切，也不把历史报错当成本次原因。
    controller.last_error = "历史报错"
    result = await controller.probe_now(switch=True)
    assert calls == ["jp"]
    assert result["probe_outcome"] == {
        "outcome": "kept",
        "target_key": "",
        "reason": "already_best",
        "error": "",
    }
    assert result["runtime"]["switch_candidate"] == ""

    # 冷却期内遇在途请求：排队等待空闲，状态不是冷却中。
    scores[:] = [_score("jp", 118.6), _score("ap", 100.0)]
    verdicts.append((False, ngrok_route.DRAIN_TIMEOUT_DETAIL))
    result = await controller.probe_now(switch=True)
    assert result["probe_outcome"]["outcome"] == "queued"
    assert result["runtime"]["state"] == "pending_idle"


async def test_periodic_check_optimizes_route_while_public_health_is_ok(monkeypatch):
    """公网自检正常时也测速：候选达到自动门槛且空闲就切，否则不动。"""
    calls: list[str] = []

    async def fake_switch(key: str) -> tuple[bool, str]:
        calls.append(key)
        return True, ""

    current_scores: list[dict] = []

    async def fake_probe() -> list[dict]:
        return list(current_scores)

    monkeypatch.setattr(ngrok_route, "probe_public_health", _fake_healthy)
    monkeypatch.setattr(ngrok_route, "probe_candidates", fake_probe)
    activity = GatewayActivity()
    controller = NgrokRouteController(
        WebShareConfig("demo.example", "123", True, "ap"), activity, fake_switch
    )
    activity.last_interactive_at = time.monotonic() - 200.0

    current_scores[:] = [_score("ap", 200.0), _score("jp", 175.0)]
    await controller._periodic_check()
    assert calls == []

    current_scores[:] = [_score("ap", 210.9), _score("jp", 118.6)]
    await controller._periodic_check()
    assert calls == ["jp"]
    assert controller.current_key == "jp"


class _FakeUpstreamResponse:
    def __init__(self, payload: dict) -> None:
        self.status_code = 200
        self.headers = httpx.Headers({"content-type": "application/json"})
        self._payload = payload
        self._body = json.dumps(payload).encode("utf-8")
        self.closed = False

    async def aread(self) -> bytes:
        return self._body

    def json(self) -> dict:
        return dict(self._payload)

    async def aclose(self) -> None:
        self.closed = True

    async def aiter_raw(self):
        yield self._body


class _FakeAsyncClient:
    def __init__(self, persisted: dict) -> None:
        self.persisted = dict(persisted)
        self.calls: list[dict] = []

    def build_request(
        self,
        method: str,
        url: httpx.URL,
        headers: dict | None = None,
        content=None,
    ) -> dict:
        return {
            "method": method,
            "url": str(url),
            "headers": headers or {},
            "content": content,
        }

    async def send(self, request: dict, stream: bool = False) -> _FakeUpstreamResponse:
        content = request.get("content")
        if content is not None and hasattr(content, "__aiter__"):
            chunks = []
            async for chunk in content:
                chunks.append(chunk)
            request["content"] = b"".join(chunks)
        self.calls.append(request)
        if request["method"] == "PUT":
            payload = json.loads(request["content"].decode("utf-8"))
            self.persisted = {**self.persisted, **payload}
        return _FakeUpstreamResponse(self.persisted)


async def test_gateway_intercepts_remote_settings_get_put_and_probe(monkeypatch):
    calls: list[str] = []

    async def fake_switch(key: str) -> tuple[bool, str]:
        calls.append(key)
        return True, ""

    async def fake_probe() -> list[dict]:
        return [
            {
                "key": key,
                "url": url,
                "reachable": True,
                "p50_ms": 40.0 if key == "jp" else 200.0,
                "p90_ms": 60.0 if key == "jp" else 240.0,
                "effective_ms": 40.0 if key == "jp" else 200.0,
                "failure_rate": 0.0,
            }
            for key, url in NGROK_ROUTE_CANDIDATES
        ]

    async def fake_health(domain: str, count: int = 3) -> dict:
        return {"ok": True, "probes": 3, "failures": 0, "p50_s": 0.2, "p90_s": 0.3}

    monkeypatch.setattr(ngrok_route, "probe_candidates", fake_probe)
    monkeypatch.setattr(ngrok_route, "probe_public_health", fake_health)
    persisted = {
        "configured": True,
        "domain": "demo.example",
        "share_active": False,
        "auto_route": True,
        "preferred_route": "ap",
        "candidates": [],
        "scores": [],
        "scores_at": None,
        "runtime": None,
    }
    gateway = gateway_module.create_gateway(
        "http://backend.local", host="127.0.0.1", token="secret"
    )
    fake_client = _FakeAsyncClient(persisted)
    gateway.state.client = fake_client
    share_config = WebShareConfig("demo.example", "123", True, "ap")
    controller = NgrokRouteController(share_config, gateway.state.activity, fake_switch)
    gateway.state.route_controller = controller
    transport = httpx.ASGITransport(app=gateway)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        response = await client.get("/api/settings/remote")
        assert response.status_code == 200
        payload = response.json()
        assert payload["share_active"] is True
        assert payload["runtime"]["current_key"] == "ap"
        assert payload["runtime"]["in_flight"] == 0
        assert [call["method"] for call in fake_client.calls] == ["GET"]
        assert gateway.state.activity.in_flight == 0

        response = await client.put(
            "/api/settings/remote",
            json={"auto_route": True, "preferred_route": "jp"},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["preferred_route"] == "jp"
        assert payload["runtime"]["current_key"] == "jp"
        assert [call["method"] for call in fake_client.calls] == ["GET", "PUT"]
        put_call = fake_client.calls[-1]
        assert json.loads(put_call["content"].decode("utf-8")) == {
            "auto_route": True,
            "preferred_route": "jp",
        }
        assert calls == ["jp"]
        assert gateway.state.activity.in_flight == 0

        call_count = len(fake_client.calls)
        response = await client.post("/api/settings/remote/probe", json={"switch": False})
        assert response.status_code == 200
        payload = response.json()
        assert payload["scores"]
        assert payload["runtime"]["current_key"] == "jp"
        assert len(fake_client.calls) == call_count
        assert gateway.state.activity.in_flight == 0

        # 手动切换结果随测速接口原样返回。
        response = await client.post("/api/settings/remote/probe", json={"switch": True})
        assert response.status_code == 200
        assert response.json()["probe_outcome"]["reason"] == "already_best"


async def test_gateway_without_controller_forwards_remote_settings_unchanged():
    persisted = {
        "configured": False,
        "domain": "",
        "share_active": False,
        "auto_route": True,
        "preferred_route": "",
        "candidates": [],
        "scores": [],
        "scores_at": None,
        "runtime": None,
    }
    gateway = gateway_module.create_gateway("http://backend.local", host="127.0.0.1")
    fake_client = _FakeAsyncClient(persisted)
    gateway.state.client = fake_client
    transport = httpx.ASGITransport(app=gateway)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        response = await client.get("/api/settings/remote")
        assert response.status_code == 200
        assert response.json() == persisted
    assert [call["method"] for call in fake_client.calls] == ["GET"]
    assert gateway.state.activity.in_flight == 0


class _FakeStreamUpstream:
    def __init__(self, *, fail: bool = False) -> None:
        self.status_code = 200
        self.headers = httpx.Headers({"content-type": "text/event-stream"})
        self.closed = 0
        self.fail = fail

    async def aiter_raw(self):
        yield b'data: {"seq":1}\n\n'
        if self.fail:
            raise RuntimeError("upstream stream failed")
        yield b'data: {"seq":2}\n\n'

    async def aclose(self) -> None:
        self.closed += 1


class _StreamAsyncClient:
    def __init__(self, response: _FakeStreamUpstream) -> None:
        self.response = response

    def build_request(self, method, url, headers=None, content=None) -> dict:
        return {"method": method, "url": str(url), "headers": headers or {}, "content": content}

    async def send(self, request: dict, stream: bool = False) -> _FakeStreamUpstream:
        return self.response


async def test_gateway_stream_releases_upstream_and_activity_once():
    gateway = gateway_module.create_gateway("http://backend.local", host="127.0.0.1")
    upstream = _FakeStreamUpstream()
    gateway.state.client = _StreamAsyncClient(upstream)
    activity = gateway.state.activity
    leaves: list[bool] = []
    original_leave = activity.leave

    def spy_leave(*, is_stream: bool = False) -> None:
        leaves.append(is_stream)
        original_leave(is_stream=is_stream)

    activity.leave = spy_leave  # type: ignore[method-assign]
    transport = httpx.ASGITransport(app=gateway)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        response = await client.get("/api/chat/turns/1")
    assert response.status_code == 200
    assert b'"seq":2' in response.content
    assert upstream.closed == 1
    assert leaves == [True]
    assert activity.in_flight == 0 and activity.active_streams == 0


async def test_gateway_stream_error_still_releases_upstream_and_activity():
    gateway = gateway_module.create_gateway("http://backend.local", host="127.0.0.1")
    upstream = _FakeStreamUpstream(fail=True)
    gateway.state.client = _StreamAsyncClient(upstream)
    activity = gateway.state.activity
    leaves: list[bool] = []
    original_leave = activity.leave

    def spy_leave(*, is_stream: bool = False) -> None:
        leaves.append(is_stream)
        original_leave(is_stream=is_stream)

    activity.leave = spy_leave  # type: ignore[method-assign]
    transport = httpx.ASGITransport(app=gateway, raise_app_exceptions=True)
    with pytest.raises(RuntimeError, match="upstream stream failed"):
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            await client.get("/api/chat/turns/1")
    assert upstream.closed == 1
    assert leaves == [True]
    assert activity.in_flight == 0 and activity.active_streams == 0


async def test_server_switch_drain_timeout_returns_controlled_reason(monkeypatch, tmp_path):
    share_config = WebShareConfig("demo.example", "123", True, "ap")
    activity = GatewayActivity()
    server, commands = _make_server(monkeypatch, tmp_path, share_config, activity=activity)
    server._spawn()
    old_agent = server.agent
    new_agent = _FakeProcess(lines=['{"msg":"started tunnel"}\n'])

    def fake_popen(command: list[str], *args, **kwargs):
        commands.append(list(command))
        return new_agent

    monkeypatch.setattr(share.subprocess, "Popen", fake_popen)
    activity.enter("GET", "api/chat/stream")
    activity.mark_stream()
    try:
        ok, error = await server.switch_route("jp", drain_timeout=0.05)
    finally:
        activity.leave(is_stream=True)
    assert ok is False
    assert error == ngrok_route.DRAIN_TIMEOUT_DETAIL
    assert server.agent is old_agent
    assert old_agent.terminated is False
    assert new_agent.terminated is True
    await server._stop_agent()


async def test_controller_drain_timeout_keeps_pending_without_penalty():
    async def fake_switch(key: str) -> tuple[bool, str]:
        return False, ngrok_route.DRAIN_TIMEOUT_DETAIL

    share_config = WebShareConfig("demo.example", "123", False, "ap")
    activity = GatewayActivity()
    controller = NgrokRouteController(share_config, activity, fake_switch)
    controller.current_key = "ap"
    controller.current_url = NGROK_ROUTE_URLS["ap"]
    assert await controller._switch_to("jp") is False
    assert controller.penalties == {}
    assert controller.pending_target_key == "jp"
    assert controller.state == "pending_idle"
    assert controller.current_key == "ap"
    assert controller.last_error == ngrok_route.DRAIN_TIMEOUT_DETAIL

    async def tuple_switch(key: str) -> tuple[bool, str, str]:
        return False, "busy", ngrok_route.DRAIN_TIMEOUT_REASON

    controller.switch_fn = tuple_switch
    assert await controller._switch_to("au") is False
    assert controller.penalties == {}
    assert controller.pending_target_key == "au"
    assert controller.state == "pending_idle"


async def test_controller_retries_pending_route_when_idle_without_auto_route(monkeypatch):
    calls: list[str] = []

    async def fake_switch(key: str) -> tuple[bool, str]:
        calls.append(key)
        if len(calls) == 1:
            return False, ngrok_route.DRAIN_TIMEOUT_DETAIL
        return True, ""

    share_config = WebShareConfig("demo.example", "123", False, "ap")
    activity = GatewayActivity()
    controller = NgrokRouteController(share_config, activity, fake_switch)
    controller.current_key = "ap"
    controller.current_url = NGROK_ROUTE_URLS["ap"]
    assert await controller._switch_to("jp") is False
    assert controller.pending_target_key == "jp"
    assert controller.state == "pending_idle"
    activity.last_interactive_at = time.monotonic() - 200.0
    monkeypatch.setattr(ngrok_route, "PENDING_POLL_INTERVAL", 0.01)
    stop = asyncio.Event()
    loop_task = asyncio.create_task(controller.run_loop(stop))
    try:
        for _ in range(100):
            if len(calls) >= 2:
                break
            await asyncio.sleep(0.01)
        assert calls == ["jp", "jp"]
        assert controller.current_key == "jp"
        assert controller.pending_target_key == ""
    finally:
        stop.set()
        controller._wakeup.set()
        await asyncio.gather(loop_task, return_exceptions=True)


async def test_controller_pending_switch_waits_for_busy_state_without_spinning(monkeypatch):
    calls: list[str] = []

    async def fake_switch(key: str) -> tuple[bool, str]:
        calls.append(key)
        return False, ngrok_route.DRAIN_TIMEOUT_DETAIL

    share_config = WebShareConfig("demo.example", "123", False, "ap")
    activity = GatewayActivity()
    busy = True
    controller = NgrokRouteController(share_config, activity, fake_switch, is_busy_fn=lambda: busy)
    controller.current_key = "ap"
    controller.current_url = NGROK_ROUTE_URLS["ap"]
    activity.last_interactive_at = time.monotonic() - 200.0
    assert await controller._switch_to("jp") is False
    assert controller._wakeup.is_set() is False
    monkeypatch.setattr(ngrok_route, "PENDING_POLL_INTERVAL", 0.01)
    stop = asyncio.Event()
    loop_task = asyncio.create_task(controller.run_loop(stop))
    try:
        await asyncio.sleep(0.05)
        # is_busy_fn 仍为 True 时即使活动计数空闲也不切换。
        assert calls == ["jp"]
        busy = False
        activity.enter("POST", "api/chat")
        await asyncio.sleep(0.05)
        assert calls == ["jp"]
        activity.leave()
        activity.last_interactive_at = time.monotonic() - 200.0
        for _ in range(100):
            if len(calls) >= 2:
                break
            await asyncio.sleep(0.01)
        assert calls == ["jp", "jp"]
    finally:
        stop.set()
        controller._wakeup.set()
        await asyncio.gather(loop_task, return_exceptions=True)


async def test_cancelled_pooled_switch_terminates_unactivated_agent(monkeypatch, tmp_path):
    share_config = WebShareConfig("demo.example", "123", True, "ap")
    activity = GatewayActivity()
    server, commands = _make_server(monkeypatch, tmp_path, share_config, activity=activity)
    server._spawn()
    old_agent = server.agent
    new_agent = _FakeProcess(lines=['{"msg":"started tunnel"}\n'])

    def fake_popen(command: list[str], *args, **kwargs):
        commands.append(list(command))
        return new_agent

    monkeypatch.setattr(share.subprocess, "Popen", fake_popen)

    async def slow_wait(proc, signal, timeout):
        await asyncio.sleep(30)
        return "started", ""

    monkeypatch.setattr(server, "_wait_for_started", slow_wait)
    task = asyncio.create_task(server.switch_route("jp"))
    try:
        for _ in range(100):
            if len(commands) >= 2:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert new_agent.terminated is True
        assert old_agent.terminated is False
        assert server.agent is old_agent
        assert server.route_key == "ap"
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await server._stop_agent()


async def test_cancelled_fallback_switch_cleans_new_agent_and_recovers(monkeypatch, tmp_path):
    share_config = WebShareConfig("demo.example", "123", True, "ap")
    activity = GatewayActivity()
    server, commands = _make_server(monkeypatch, tmp_path, share_config, activity=activity)
    server._spawn()
    server.pooling_supported = False
    old_agent = server.agent
    new_agent = _FakeProcess()
    replacement = _FakeProcess()
    scheduled = [new_agent, replacement]

    def fake_popen(command: list[str], *args, **kwargs):
        commands.append(list(command))
        return scheduled.pop(0)

    monkeypatch.setattr(share.subprocess, "Popen", fake_popen)

    async def slow_wait(proc, signal, timeout):
        await asyncio.sleep(30)
        return "started", ""

    monkeypatch.setattr(server, "_wait_for_started", slow_wait)
    task = asyncio.create_task(server.switch_route("jp"))
    try:
        for _ in range(100):
            if len(commands) >= 2 and server.agent is None:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert old_agent.terminated is True
        assert new_agent.terminated is True
        assert server.agent is None
        assert server._switching is False
        assert server._needs_restart is True
        controller = NgrokRouteController(share_config, activity, server.switch_route)
        assert controller.snapshot()["share_active"] is False
        delays: list[float] = []

        async def record_backoff(self, delay: float) -> bool:
            delays.append(delay)
            return False

        monkeypatch.setattr(share._SharedServer, "_wait_backoff", record_backoff)
        assert await server.on_tick(0) is False
        assert delays == [share._BACKOFF_BASE]
        assert server.agent is replacement
        assert server._needs_restart is False
        assert controller.snapshot()["share_active"] is True
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await server._stop_agent()


async def test_failed_fallback_and_rollback_remains_recoverable(monkeypatch, tmp_path):
    share_config = WebShareConfig("demo.example", "123", True, "ap")
    activity = GatewayActivity()
    server, commands = _make_server(monkeypatch, tmp_path, share_config, activity=activity)
    server._spawn()
    server.pooling_supported = False
    old_agent = server.agent
    new_agent = _FakeProcess(lines=['{"lvl":"error","msg":"failed"}\n'], returncode=1)
    replacement = _FakeProcess()
    attempts: list[str] = []

    def fake_popen(command: list[str], *args, **kwargs):
        commands.append(list(command))
        attempts.append("spawn")
        if len(attempts) == 1:
            return new_agent
        if len(attempts) == 2:
            raise OSError("rollback unavailable")
        return replacement

    monkeypatch.setattr(share.subprocess, "Popen", fake_popen)
    ok, error = await server.switch_route("jp")
    assert ok is False
    assert error
    assert old_agent.terminated is True
    assert server.agent is None
    assert server._needs_restart is True
    assert server._switching is False
    assert server.route_key == "ap"
    controller = NgrokRouteController(share_config, activity, server.switch_route)
    assert controller.snapshot()["share_active"] is False

    async def no_backoff(self, delay: float) -> bool:
        return False

    monkeypatch.setattr(share._SharedServer, "_wait_backoff", no_backoff)
    try:
        assert await server.on_tick(0) is False
        assert server.agent is replacement
        assert server._needs_restart is False
        assert controller.snapshot()["share_active"] is True
    finally:
        await server._stop_agent()


async def test_controller_scheduling_wakeup_warmup_first_degradation_and_stale_pending(monkeypatch):
    calls: list[str] = []

    async def fake_switch(key: str) -> tuple[bool, str]:
        calls.append(key)
        return False, ngrok_route.DRAIN_TIMEOUT_DETAIL

    activity = GatewayActivity()
    share_config = WebShareConfig("demo.example", "123", False, "")
    controller = NgrokRouteController(share_config, activity, fake_switch)

    # 1. drain_timeout 挂起 pending_idle 后不唤醒 _wakeup，避免 _run_checks 立即自旋。
    assert controller._wakeup.is_set() is False
    assert await controller._switch_to("jp") is False
    assert controller.pending_target_key == "jp"
    assert controller.state == "pending_idle"
    assert controller._wakeup.is_set() is False

    # 2. _warmup_scores 只等待 stop_event，绝不消费或清空 _wakeup。
    controller._wakeup.set()

    async def fast_probe() -> list[dict]:
        return [_score("ap", 100.0), _score("jp", 200.0)]

    monkeypatch.setattr(ngrok_route, "probe_candidates", fast_probe)
    monkeypatch.setattr(ngrok_route, "INITIAL_PROBE_DELAY", 0.01)
    stop = asyncio.Event()
    await controller._warmup_scores(stop)
    assert controller._wakeup.is_set() is True

    # 3. probe_now(switch=True) 测速证实当前已最优时，清理非 preferred_route 的陈旧挂起目标。
    monkeypatch.setattr(ngrok_route, "probe_public_health", _fake_healthy)
    result = await controller.probe_now(switch=True)
    assert result["probe_outcome"]["reason"] == "already_best"
    assert controller.pending_target_key == ""
    assert controller.state == "idle"

    # 4. 首次公网劣化（bad_runs=0）不再早退跳过测速，应与健康时一致继续评估并按门槛优选。
    calls.clear()
    degraded_switch_calls: list[str] = []

    async def ok_switch(key: str) -> tuple[bool, str]:
        degraded_switch_calls.append(key)
        return True, ""

    controller.switch_fn = ok_switch
    controller._auto_route = True
    controller.bad_runs = 0
    activity.last_interactive_at = time.monotonic() - 200.0

    async def degraded_health(domain: str, count: int = 3) -> dict:
        return {"ok": False, "probes": 3, "failures": 1, "p50_s": 2.5, "p90_s": 3.0}

    async def faster_jp() -> list[dict]:
        return [_score("ap", 220.0), _score("jp", 110.0)]

    monkeypatch.setattr(ngrok_route, "probe_public_health", degraded_health)
    monkeypatch.setattr(ngrok_route, "probe_candidates", faster_jp)
    await controller._periodic_check()
    assert degraded_switch_calls == ["jp"]
    assert controller.current_key == "jp"

    # 5. 热切锁持有期间 _restore_or_settle/_settle_state 必须保留 switching 状态。
    async with controller._switch_lock:
        controller.state = "probing"
        controller._restore_or_settle("idle")
        assert controller.state == "switching"
        controller._settle_state()
        assert controller.state == "switching"
