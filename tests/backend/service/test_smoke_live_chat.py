"""验证 scripts/smoke_live_chat.py 的离线契约：SSE 解析、参数默认安全与预检模式。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


def _load_smoke_module():
    path = Path(__file__).resolve().parents[3] / "scripts" / "smoke_live_chat.py"
    spec = importlib.util.spec_from_file_location("smoke_live_chat", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_default_cli_args_do_not_enable_live():
    smoke = _load_smoke_module()
    args = smoke.build_arg_parser().parse_args([])
    assert args.live is False
    assert args.scenario == "memory-correct"
    assert args.archive_after is False


def test_parse_sse_lines_extracts_session_tools_and_done():
    smoke = _load_smoke_module()
    raw = [
        b"event: start\n",
        b'data: {"type": "start", "session_id": "s-test-1"}\n',
        b"\n",
        b"event: tool_start\n",
        b'data: {"type": "tool_start", "name": "correct"}\n',
        b"\n",
        b"event: tool_end\n",
        b'data: {"type": "tool_end", "name": "correct", "ok": true, "text": "correct"}\n',
        b"\n",
        b"event: done\n",
        b'data: {"type": "done", "session_id": "s-test-1", "text": "done reply", "steps": 2}\n',
        b"\n",
    ]
    parsed = smoke.parse_sse_lines(raw)
    assert parsed["session_id"] == "s-test-1"
    assert parsed["reply"] == "done reply"
    assert parsed["steps"] == 2
    assert parsed["error"] is None
    assert [e["name"] for e in parsed["tool_events"]] == ["correct", "correct"]


def test_dry_run_main_never_calls_chat(monkeypatch, capsys):
    smoke = _load_smoke_module()
    called = {"chat": False}

    def fake_preflight(base_url, db_path):
        return {"mode": "dry-run", "base_url": base_url, "gateway_reachable": True}

    def forbid_chat(*args, **kwargs):
        called["chat"] = True
        raise AssertionError("dry-run must not call chat")

    monkeypatch.setattr(smoke, "preflight", fake_preflight)
    monkeypatch.setattr(smoke.GatewayClient, "chat", forbid_chat)

    code = smoke.main(["--scenario", "all"])
    assert code == 0
    assert called["chat"] is False
    output = json.loads(capsys.readouterr().out)
    assert output["mode"] == "dry-run"
