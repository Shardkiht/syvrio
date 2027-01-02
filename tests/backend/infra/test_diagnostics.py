from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import syvrio
from syvrio.backend.infra.observability import diagnostics
from syvrio.backend.infra.persistence.paths import runtime_path
from syvrio.backend.infra.system.diagnostics import start_diagnostics

pytestmark = pytest.mark.config


@pytest.fixture(autouse=True)
def close_diagnostics():
    diagnostics.stop_diagnostics()
    yield
    diagnostics.stop_diagnostics()


def read_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_chained_error_retains_traceback_and_reason_without_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMPLE_API_KEY", "synthetic-credential-123")
    path = start_diagnostics()
    assert path == runtime_path() / "logs" / "syvrio.log"
    assert start_diagnostics() == path
    try:
        try:
            raise ValueError("api_key=synthetic-inline-456 bearer synthetic-auth-789")
        except ValueError as cause:
            raise RuntimeError("Request failed: synthetic-credential-123") from cause
    except RuntimeError as error:
        diagnostics.record_event(
            "chat.failed",
            error,
            busy=True,
            queued=2,
            content="private conversation",
            follow="private memory",
        )
    diagnostics.stop_diagnostics()
    events = read_events(path)
    assert [event["event"] for event in events] == ["app.start", "chat.failed", "app.stop"]
    detail = events[1]["traceback"]
    assert "ValueError" in detail and "RuntimeError" in detail
    assert "Request failed" in detail and "test_chained_error" in detail
    assert "synthetic-credential-123" not in detail
    assert "synthetic-inline-456" not in detail
    assert "synthetic-auth-789" not in detail
    assert events[1]["state"] == {"busy": True, "queued": 2}
    assert "private conversation" not in path.read_text(encoding="utf-8")


def test_rotation_limits_files_and_keeps_valid_json(tmp_path, monkeypatch):
    path = start_diagnostics()
    diagnostics._handler.maxBytes = 800
    for _ in range(40):
        diagnostics.record_event("reading.changed", follow=False, scroll_y=20)
    diagnostics.stop_diagnostics()
    files = list(path.parent.glob("syvrio.log*"))
    assert len(files) == 4
    assert all(file.stat().st_size < 800 for file in files)
    assert all(read_events(file) for file in files)
    assert read_events(path)[-1]["event"] == "app.stop"


def test_threaded_events_drain_at_shutdown():
    path = start_diagnostics()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: diagnostics.record_event("chat.failed"), range(100)))
    diagnostics.stop_diagnostics()
    assert len(read_events(path)) == 102


def test_full_queue_does_not_block_producer(monkeypatch):
    from queue import Full

    path = start_diagnostics()

    def full(*args, **kwargs):
        raise Full

    with monkeypatch.context() as patch:
        patch.setattr(diagnostics._queue, "put_nowait", full)
        diagnostics.record_event("reading.changed", follow=False)
    diagnostics.stop_diagnostics()
    assert len(read_events(path)) == 2


def test_cli_entrypoint_logs_unhandled_error(tmp_path, monkeypatch):
    from syvrio.cli import commands as cli

    def fail(**kwargs):
        raise RuntimeError("synthetic command failure")

    monkeypatch.setattr(cli, "app", fail)
    config_file = tmp_path / "synthetic-private.toml"
    config_file.touch()
    monkeypatch.setattr(cli.sys, "argv", ["syvrio", "--config", str(config_file), "status"])
    with pytest.raises(RuntimeError, match="synthetic command failure"):
        cli.main()
    path = runtime_path() / "logs" / "syvrio.log"
    events = read_events(path)
    assert [event["event"] for event in events] == ["app.start", "cli.failed", "app.stop"]
    assert "synthetic command failure" in events[1]["traceback"]
    assert events[1]["state"] == {"command": "unknown"}


def test_keyring_failure_is_reported_once_and_scrubbed_for_all_readers(monkeypatch):
    import keyring

    from syvrio.backend.infra.config import LLMConfig, read_api_key

    monkeypatch.setattr(diagnostics, "_RECORDED_ONCE", set())
    monkeypatch.delenv("SYVRIO_SYNTHETIC_KEY", raising=False)
    monkeypatch.setenv("DIAGNOSTIC_TEST_TOKEN", "sample-secret-value")

    def broken(*args):
        import os

        raise RuntimeError("credential store unavailable " + os.environ["DIAGNOSTIC_TEST_TOKEN"])

    monkeypatch.setattr(keyring, "get_password", broken)
    llm = LLMConfig(api_key_env="SYVRIO_SYNTHETIC_KEY")
    assert llm.api_key() is None
    path = start_diagnostics()
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(lambda _: llm.api_key(), range(8))) == [None] * 8
    assert read_api_key("SYVRIO_SYNTHETIC_KEY") == ""
    diagnostics.stop_diagnostics()
    assert llm.api_key() is None
    events = [event for event in read_events(path) if event["event"] == "degraded.keyring"]
    assert len(events) == 1
    detail = events[0]["traceback"]
    assert "credential store unavailable" in detail and "RuntimeError" in detail
    assert "sample-secret-value" not in path.read_text(encoding="utf-8")


def test_all_record_event_literals_are_allowlisted():
    """record_event() 会静默丢弃未列入 _EVENTS 的事件名。

    遗漏登记的新事件会无声消失，曾导致误判更新失败原因。
    此检查保持事件名与允许列表一致，动态生成的 latency.* 名称按前缀覆盖。
    """
    import re

    root = Path(syvrio.__file__).parent
    pattern = re.compile(
        r"""(?:record_event|record_once)\(\s*(f?)["']([a-z][a-z0-9_.]*)["']""", re.S
    )
    used: set[str] = set()
    dynamic_prefixes: set[str] = set()
    for path in root.rglob("*.py"):
        for fstring, name in pattern.findall(path.read_text(encoding="utf-8")):
            if fstring:
                dynamic_prefixes.add(name)
            else:
                used.add(name)
    unknown = {
        name
        for name in used
        if name not in diagnostics._EVENTS
        and not any(name.startswith(prefix) for prefix in dynamic_prefixes)
    }
    assert not unknown, f"record_event names missing from _EVENTS: {sorted(unknown)}"
