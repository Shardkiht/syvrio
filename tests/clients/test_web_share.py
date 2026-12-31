from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import stat
import sys
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from typer.testing import CliRunner

from syvrio.backend.infra.base.errors import SyvrioError
from syvrio.backend.infra.config import WebShareConfig, load_config
from syvrio.cli.commands import app
from syvrio.clients.web import share

pytestmark = pytest.mark.web


@pytest.fixture(autouse=True)
def share_client(monkeypatch, resident_backend, tmp_path):
    owner, client = resident_backend
    entry = tmp_path / "service.toml"
    entry.write_text(f'vault = "{owner._service.config.vault.as_posix()}"\n', encoding="utf-8")
    owner._service.config_path = entry
    monkeypatch.setattr(share, "ResidentClient", lambda *args: client)


def test_share_confirmation_settings_and_private_default(monkeypatch, tmp_path):
    entry = tmp_path / "service.toml"
    before = entry.read_text(encoding="utf-8")
    calls = []
    monkeypatch.setattr(share.shutil, "which", lambda name: "/bin/ngrok")
    monkeypatch.setattr(share, "run_server", lambda *a, **kw: calls.append((a, kw)))
    runner = CliRunner()
    args = ["web", "share", "--config", str(entry), "--port", "9432"]
    flags = ["--domain", "demo.ngrok-free.dev", "--github-id", "12345"]
    assert runner.invoke(app, args + flags, input="n\n").exit_code != 0
    assert entry.read_text(encoding="utf-8") == before and not calls
    assert runner.invoke(app, args + flags + ["--yes"]).exit_code == 0
    assert load_config(entry).web_share == WebShareConfig("demo.ngrok-free.dev", "12345")
    # web_share 写入主库 settings 表，不改动静态 service.toml。
    assert entry.read_text(encoding="utf-8") == before
    assert runner.invoke(app, args + ["--yes"]).exit_code == 0
    assert calls[0] == calls[1]
    assert calls[0][0] == ("127.0.0.1", 9432)
    assert calls[0][1]["domains"] == ["demo.ngrok-free.dev"]
    monkeypatch.setattr(
        "syvrio.clients.web.server.run_server", lambda *a, **kw: calls.append((a, kw))
    )
    assert runner.invoke(app, ["web", "--config", str(entry)]).exit_code == 0
    assert calls[-1][1]["domains"] == [] and "share" not in calls[-1][1]


@pytest.mark.parametrize(
    "extra",
    [
        [],
        ["--github-id", "0"],
        ["--github-id", "123' || true"],
        ["--github-id", "123", "--host", "0.0.0.0"],
        ["--github-id", "123", "--map-only"],
    ],
)
def test_invalid_share_never_starts(monkeypatch, extra):
    monkeypatch.setattr(share, "run_server", lambda *a, **kw: pytest.fail("gateway launched"))
    assert (
        CliRunner()
        .invoke(app, ["web", "share", "--domain", "demo.example", "--yes", *extra])
        .exit_code
        != 0
    )


def test_ngrok_argv_and_restricted_policy(monkeypatch, tmp_path):
    monkeypatch.setattr(share.tempfile, "gettempdir", lambda: str(tmp_path))

    def inspect(server):
        args = server.command
        assert args[:5] == [
            "ngrok",
            "http",
            "http://127.0.0.1:9876",
            "--url",
            "https://demo.example",
        ]
        assert "--inspect=false" in args
        policy_path = Path(args[args.index("--traffic-policy-file") + 1])
        assert server.policy_dir == policy_path.parent
        assert server.policy is not None
        written = share._write_policy_file(server.policy_dir, server.policy)
        assert written == policy_path
        if hasattr(os, "getuid"):
            assert stat.S_IMODE(os.stat(server.policy_dir).st_mode) == 0o700
            assert stat.S_IMODE(os.stat(written).st_mode) == 0o600
        rules = json.loads(written.read_text(encoding="utf-8"))["on_http_request"]
        protected = (
            "!(req.method in ['GET', 'HEAD'] && req.url.path in "
            "['/manifest.webmanifest', '/syvrio.svg', '/icon-192.png', '/icon-512.png', '/apple-touch-icon.png'])"
        )
        assert rules == [
            {
                "expressions": [protected],
                "actions": [{"type": "oauth", "config": {"provider": "github"}}],
            },
            {
                "expressions": [
                    f"{protected} && !(actions.ngrok.oauth.identity.provider_user_id in ['123'])"
                ],
                "actions": [{"type": "deny", "config": {"status_code": 403}}],
            },
        ]

    monkeypatch.setattr(share._SharedServer, "run", inspect)
    share.run_shared_gateway(FastAPI(), 9876, WebShareConfig("demo.example", "123"))


async def test_repeated_immediate_agent_exit_stops_the_gateway(monkeypatch):
    # 使用真实的 Uvicorn 与子进程，监听范围仅限本机。
    monkeypatch.setattr(share, "_BACKOFF_BASE", 0.01)
    monkeypatch.setattr(share, "_FATAL_GRACE", 0.0)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = share._SharedServer(
            uvicorn.Config(FastAPI(), lifespan="off"), [sys.executable, "-c", "pass"]
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            await asyncio.wait_for(task, timeout=10)
        finally:
            server.should_exit = True
            await task
    assert server.fatal_failures == share._MAX_FATAL_FAILURES
    assert "连续失败" in server.failure
    assert server.agent is not None and server.agent.poll() is not None


async def test_gateway_exit_stops_a_running_agent():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = share._SharedServer(
            uvicorn.Config(FastAPI(), lifespan="off"),
            [sys.executable, "-c", "import time; time.sleep(60)"],
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while server.agent is None:
                    await asyncio.sleep(0.01)
            server.should_exit = True
            await asyncio.wait_for(task, timeout=6)
        finally:
            server.should_exit = True
            await task
    assert server.agent is not None and server.agent.poll() is not None
    assert not server.failure


class _FakeAgent:
    """替身进程：poll() 返回预设退出码，避免测试依赖真实 ngrok。"""

    def __init__(self, code: int | None) -> None:
        self.returncode = code
        self.terminated = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int | None:
        return self.returncode


def _server() -> share._SharedServer:
    server = share._SharedServer(uvicorn.Config(FastAPI(), lifespan="off"), ["ngrok"])
    server.first_started_at = time.monotonic()
    return server


class _CollectingHandler(logging.Handler):
    """直接挂在目标 logger 上采集记录，不依赖 uvicorn 是否已关闭向 root 的传播。"""

    def __init__(self, records: list[logging.LogRecord]) -> None:
        super().__init__(level=logging.ERROR)
        self.records = records

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _record_backoff(monkeypatch) -> list[float]:
    delays: list[float] = []

    async def record(self, delay: float) -> bool:
        delays.append(delay)
        return False

    monkeypatch.setattr(share._SharedServer, "_wait_backoff", record)
    return delays


def _exited_after(seconds: float) -> tuple[_FakeAgent, float]:
    return _FakeAgent(1), time.monotonic() - seconds


async def test_transient_exit_restarts_with_capped_exponential_backoff(monkeypatch):
    delays = _record_backoff(monkeypatch)
    spawned: list[_FakeAgent] = []
    monkeypatch.setattr(
        share.subprocess,
        "Popen",
        lambda command, *args, **kwargs: spawned.append(_FakeAgent(None)) or spawned[-1],
    )
    server = _server()
    for expected in (1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0):
        server.agent, server.started_at = _exited_after(share._FATAL_WINDOW + 1)
        assert await server.on_tick(0) is False
        assert delays[-1] == expected
    assert len(spawned) == 7
    assert server.fatal_failures == 0
    assert not server.failure


async def test_stable_run_resets_the_backoff(monkeypatch):
    delays = _record_backoff(monkeypatch)
    monkeypatch.setattr(
        share.subprocess, "Popen", lambda command, *args, **kwargs: _FakeAgent(None)
    )
    server = _server()
    server.restarts = 5
    server.fatal_failures = 2
    server.agent, server.started_at = _exited_after(share._STABLE_WINDOW + 1)
    assert await server.on_tick(0) is False
    assert delays == [share._BACKOFF_BASE]
    assert server.restarts == 1
    assert server.fatal_failures == 0


async def test_immediate_failures_stop_after_the_fatal_limit(monkeypatch):
    _record_backoff(monkeypatch)
    monkeypatch.setattr(share, "_FATAL_GRACE", 0.0)
    monkeypatch.setattr(
        share.subprocess, "Popen", lambda command, *args, **kwargs: _FakeAgent(None)
    )
    server = _server()
    for _ in range(share._MAX_FATAL_FAILURES - 1):
        server.agent, server.started_at = _exited_after(0.0)
        assert await server.on_tick(0) is False
    assert not server.failure
    server.agent, server.started_at = _exited_after(0.0)
    assert await server.on_tick(0) is True
    assert server.fatal_failures == share._MAX_FATAL_FAILURES
    assert "连续失败" in server.failure


async def test_startup_outage_keeps_retrying_until_the_grace_expires(monkeypatch):
    # 启动初期恰好断网：快速退出连续发生，但宽限期未满之前只能退避重试，不能关停网关。
    delays = _record_backoff(monkeypatch)
    monkeypatch.setattr(
        share.subprocess, "Popen", lambda command, *args, **kwargs: _FakeAgent(None)
    )
    server = _server()
    for _ in range(share._MAX_FATAL_FAILURES + 3):
        server.agent, server.started_at = _exited_after(0.0)
        assert await server.on_tick(0) is False
    assert server.fatal_failures == share._MAX_FATAL_FAILURES + 3
    assert not server.failure
    assert delays[-1] == share._BACKOFF_CAP

    # 宽限期一过，同样的连续失败才判定为致命配置错误。
    server.first_started_at = time.monotonic() - share._FATAL_GRACE - 1
    server.agent, server.started_at = _exited_after(0.0)
    assert await server.on_tick(0) is True
    assert "连续失败" in server.failure


async def test_repeated_fast_exits_after_a_stable_run_escalate_to_an_error(monkeypatch):
    _record_backoff(monkeypatch)
    monkeypatch.setattr(
        share.subprocess, "Popen", lambda command, *args, **kwargs: _FakeAgent(None)
    )
    server = _server()
    server.agent, server.started_at = _exited_after(share._STABLE_WINDOW + 1)
    assert await server.on_tick(0) is False
    assert server.ever_stable is True

    records: list[logging.LogRecord] = []
    logger = logging.getLogger("uvicorn.error")
    handler = _CollectingHandler(records)
    logger.addHandler(handler)
    try:
        for _ in range(share._UNSTABLE_ESCALATION):
            server.agent, server.started_at = _exited_after(0.0)
            assert await server.on_tick(0) is False
    finally:
        logger.removeHandler(handler)
    assert server.unstable_runs == share._UNSTABLE_ESCALATION
    assert not server.failure
    assert any("authtoken" in record.getMessage() for record in records)

    # 再次跑满致命窗口后计数复位，不会一直停在升级状态。
    server.agent, server.started_at = _exited_after(share._FATAL_WINDOW + 1)
    assert await server.on_tick(0) is False
    assert server.unstable_runs == 0


async def test_backoff_exponent_stays_bounded_after_a_long_outage(monkeypatch):
    delays = _record_backoff(monkeypatch)
    monkeypatch.setattr(
        share.subprocess, "Popen", lambda command, *args, **kwargs: _FakeAgent(None)
    )
    server = _server()
    server.restarts = 100_000
    server.agent, server.started_at = _exited_after(share._FATAL_WINDOW + 1)
    assert await server.on_tick(0) is False
    assert delays == [share._BACKOFF_CAP]
    # 计数照实累加，只是不再参与指数运算。
    assert server.restarts == 100_001


async def test_backoff_stays_interruptible_for_shutdown(monkeypatch):
    monkeypatch.setattr(share, "_BACKOFF_SLICE", 0.01)
    server = _server()
    server.agent, server.started_at = _exited_after(share._FATAL_WINDOW + 1)

    async def request_exit() -> None:
        await asyncio.sleep(0.02)
        server.should_exit = True

    await asyncio.gather(server.on_tick(0), request_exit())
    assert server.agent is not None and server.agent.returncode == 1


async def test_rapid_exits_after_stable_run_keep_backing_off_instead_of_stopping(monkeypatch):
    delays = _record_backoff(monkeypatch)
    spawned: list[_FakeAgent] = []
    monkeypatch.setattr(
        share.subprocess,
        "Popen",
        lambda command, *args, **kwargs: spawned.append(_FakeAgent(None)) or spawned[-1],
    )
    server = _server()
    # 先跑满致命窗口确认配置有效，随后模拟断网期间连续快速退出。
    server.agent, server.started_at = _exited_after(share._STABLE_WINDOW + 1)
    assert await server.on_tick(0) is False
    assert server.ever_stable is True
    for expected in (2.0, 4.0, 8.0, 16.0, 30.0):
        server.agent, server.started_at = _exited_after(0.0)
        assert await server.on_tick(0) is False
        assert delays[-1] == expected
    assert len(spawned) == 6
    assert server.fatal_failures == 0
    assert not server.failure


async def test_policy_directory_is_written_in_main_loop_and_removed(monkeypatch, tmp_path):
    monkeypatch.setattr(share.tempfile, "gettempdir", lambda: str(tmp_path))
    config = WebShareConfig("demo.example", "123")
    dir_a1 = share._policy_directory(config, 9876)
    dir_a2 = share._policy_directory(config, 9876)
    dir_b = share._policy_directory(config, 9877)
    assert dir_a1 == dir_a2 != dir_b
    assert dir_a1.parent == tmp_path and dir_a1.name.startswith("syvrio-ngrok-")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = share._SharedServer(
            uvicorn.Config(FastAPI(), lifespan="off"),
            [sys.executable, "-c", "import time; time.sleep(60)"],
            policy={"on_http_request": []},
            policy_dir=dir_a1,
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while server.agent is None:
                    await asyncio.sleep(0.01)
            assert (dir_a1 / "policy.json").is_file()
            server.should_exit = True
            await asyncio.wait_for(task, timeout=6)
        finally:
            server.should_exit = True
            await task
    # 退出后必须清干净，不能在临时目录留下自己的空壳。
    assert [path for path in tmp_path.iterdir() if path.name.startswith("syvrio-ngrok-")] == []


def test_failed_bind_does_not_delete_existing_policy_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(share.tempfile, "gettempdir", lambda: str(tmp_path))
    config = WebShareConfig("demo.example", "123")
    live_dir = share._policy_directory(config, 9876)
    live_policy = share._write_policy_file(live_dir, {"on_http_request": ["live"]})

    def fail_before_main_loop(server):
        raise SystemExit(1)

    monkeypatch.setattr(share._SharedServer, "run", fail_before_main_loop)
    with pytest.raises(SystemExit):
        share.run_shared_gateway(FastAPI(), 9876, config)
    assert live_policy.is_file()
    assert json.loads(live_policy.read_text(encoding="utf-8")) == {"on_http_request": ["live"]}


def test_policy_writer_rejects_symlink_directory(tmp_path):
    target = tmp_path / "other"
    target.mkdir()
    link = tmp_path / "syvrio-ngrok-link"
    try:
        link.symlink_to(target)
    except OSError as exc:  # Windows 未开放创建符号链接的特权
        pytest.skip(f"symlink unavailable: {exc}")
    with pytest.raises(SyvrioError):
        share._write_policy_file(link, {"on_http_request": []})
