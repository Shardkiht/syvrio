"""验证真实 HTTP、进程发现、多客户端排队与重放，以及终端客户端。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path
from threading import Event, Thread

import httpx
import pytest

from syvrio.backend.composition.entry import create_api_channel as WebBackend
from syvrio.backend.entries.local.client import ResidentClient
from syvrio.backend.entries.mcp.server import build_server
from syvrio.backend.infra.llm.models import AssistantTurn
from syvrio.backend.infra.system.endpoint import client_paths, publish
from syvrio.backend.infra.system.lease import discover
from syvrio.backend.modules.memory import MemoryDraft, MemoryService
from syvrio.clients.tui.resident import ResidentChatApp
from tests.support.resident_api import create_app


def configuration(root: Path) -> Path:
    from syvrio.backend.infra.base.paths import SyvrioPaths
    from syvrio.backend.infra.persistence.settings import write_settings

    vault = root / "vault"
    runtime = root / "runtime"
    config = root / "settings.toml"
    config.write_text(
        f'vault="{vault.as_posix()}"\nruntime="{runtime.as_posix()}"\n[backup]\nenabled=false\n',
        encoding="utf-8",
    )
    (root / "search.toml").write_text("[search]\nauto_start=false\n", encoding="utf-8")
    (root / "memory.toml").write_text(
        '[retrieval]\nmethod="keyword"\n[dream]\nauto_reflect=false\n'
        "[distillation]\nextract_on_exit=false\n[recall]\nauto_recall=0\n",
        encoding="utf-8",
    )
    write_settings(
        SyvrioPaths(vault, runtime, config),
        updates={
            "llm": {
                "provider": "custom",
                "model": "local-model",
                "base_url": "http://127.0.0.1:9",
            },
            "search_routing": {
                "enabled": False,
                "providers": ["open_websearch"],
                "fetch_providers": ["open_websearch"],
            },
        },
    )
    return config


@pytest.fixture
def headless_config(tmp_path, monkeypatch):
    # 即使网页包无法导入，两个启动入口也必须可用。
    guard = tmp_path / "headless"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        'import sys\nsys.modules["syvrio.clients.web"] = None\n', encoding="utf-8"
    )
    monkeypatch.setenv("PYTHONPATH", str(guard), prepend=os.pathsep)
    monkeypatch.setenv("SYVRIO_RUNTIME", str(tmp_path / "runtime"))
    monkeypatch.setenv("SYVRIO_VAULT", str(tmp_path / "vault"))
    return configuration(tmp_path)


def test_connection_discovery_does_not_change_configuration(tmp_path, monkeypatch):
    import json

    from syvrio.backend.infra.config import load_config
    from syvrio.backend.infra.system import endpoint

    entry = tmp_path / "discovery.toml"
    vault = tmp_path / "vault"
    changed = tmp_path / "changed"
    monkeypatch.delenv("SYVRIO_CONFIG", raising=False)
    monkeypatch.setenv("SYVRIO_RUNTIME", str(tmp_path / "runtime"))
    monkeypatch.setattr(endpoint, "resolve_config_path", lambda _: entry)
    monkeypatch.setattr(endpoint, "default_config_path", lambda: entry)
    assert client_paths(None).vault_dir == endpoint.default_vault_path()
    assert not entry.exists()
    entry.write_text(f'vault = "{vault.as_posix()}"\n[recall]\nauto_recall = 1\n', encoding="utf-8")
    before = entry.read_bytes()
    assert client_paths(entry).vault_dir == vault
    assert entry.read_bytes() == before and not (tmp_path / "memory.toml").exists()
    (tmp_path / "search.toml").write_text("invalid TOML", encoding="utf-8")
    journal = tmp_path / ".syvrio-config-transaction.json"
    journal.write_text(
        json.dumps(
            {
                "entry": entry.name,
                "files": {"service.toml": f'vault = "{changed.as_posix()}"', "search.toml": ""},
            }
        ),
        encoding="utf-8",
    )
    assert client_paths(entry).vault_dir == changed
    assert journal.exists() and entry.read_bytes() == before
    assert load_config(entry).vault == changed
    assert not journal.exists()


def test_server_refuses_a_different_vault_after_acquiring_the_lease(headless_config, monkeypatch):
    from syvrio.backend.composition import server
    from syvrio.backend.composition.entry import create_api, create_api_channel
    from syvrio.backend.infra.config import ConfigError
    from syvrio.backend.infra.system.lease import BackendLease

    original = client_paths(headless_config)
    changed = headless_config.parent / "changed"
    monkeypatch.setattr(server, "client_paths", lambda _: original)
    headless_config.write_text(f'vault = "{changed.as_posix()}"', encoding="utf-8")
    with pytest.raises(ConfigError, match="Vault 或 Runtime"):
        server.serve_resident(
            headless_config,
            channel_factory=lambda service: create_api_channel(service=service),
            app_factory=create_api,
        )
    assert not changed.exists()
    with BackendLease(original):
        assert not (original.state_dir / "backend.json").exists()


def test_automatic_first_start_with_missing_default_config(tmp_path, monkeypatch):
    from syvrio.backend.infra.config import default_config_path

    home = tmp_path / "clean-home"
    home.mkdir()
    monkeypatch.chdir(home)
    for name in ("HOME", "USERPROFILE", "APPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.delenv("SYVRIO_CONFIG", raising=False)
    path = default_config_path()
    assert not path.exists()
    client = ResidentClient()
    try:
        assert client.status()["vault"] == str(tmp_path / "default-vault")
    finally:
        client.call("shutdown")


def test_foreground_backend_starts_without_the_web_package(headless_config):
    paths = client_paths(headless_config)
    process = subprocess.Popen(
        [sys.executable, "-m", "syvrio", "backend", "run", "--config", str(headless_config)]
    )
    try:
        deadline = time.monotonic() + 30
        while not (endpoint := discover(paths)):
            assert process.poll() is None and time.monotonic() < deadline, (
                "Foreground backend failed to start"
            )
            time.sleep(0.05)
        client = ResidentClient(headless_config)
        assert client.base == endpoint[0]
        client.call("shutdown")
        assert process.wait(timeout=15) == 0
        assert discover(paths) is None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


def test_stopped_deployment_reads_backup_at_the_same_path(tmp_path, headless_config):
    from syvrio.backend.infra.persistence.backup import assemble
    from syvrio.backend.modules.memory.repo.store import MemoryStore
    from syvrio.backend.modules.sessions.repo.store import SessionStore
    from syvrio.backend.modules.system import initialize_configured_vault

    initialize_configured_vault(headless_config, None)
    paths = client_paths(headless_config)
    topic = MemoryStore(paths)
    entry = topic.append("checks", "apricot")
    sessions = SessionStore(paths)
    session = sessions.create()
    sessions.rename(session, "Original conversation")
    backup = assemble(paths.vault_dir, tmp_path / "backup")

    def check_after_start(expected, previous, title):
        process = subprocess.Popen(
            [sys.executable, "-m", "syvrio", "backend", "run", "--config", str(headless_config)]
        )
        try:
            deadline = time.monotonic() + 30
            while not (endpoint := discover(paths)):
                assert process.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            client = ResidentClient.from_endpoint(endpoint)
            assert [item.id for item in client.recall(expected)] == [entry.id]
            assert not client.recall(previous)
            assert client.request("GET", f"/api/sessions/{session.id}")["title"] == title
            client.call("shutdown")
            assert process.wait(timeout=15) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)

    check_after_start("apricot", "saffron", "Original conversation")
    sessions.rename(session, "After backup")
    paths.vault_dir.rename(tmp_path / "previous")
    assemble(backup, paths.vault_dir, restore=True)
    check_after_start("apricot", "saffron", "Original conversation")


def test_automatic_process_discovery_cli_mcp_and_vault_ownership(tmp_path, headless_config):
    from fastmcp import Client

    config = headless_config
    first = ResidentClient(config)
    try:
        second = ResidentClient(config)
        assert first.base == second.base and first.view != second.view
        from syvrio.backend.modules.system import verify_local_attachments

        vault = client_paths(config).vault_dir
        assert verify_local_attachments(
            vault,
            remote_verify=lambda endpoint: ResidentClient.from_endpoint(endpoint).call(
                "verify_attachments"
            ),
        ) == tuple(first.call("verify_attachments"))
        value = first.memorize(MemoryDraft(text="Local test prefers tea", topic="habits"))
        assert second.read_topic("habits")["entries"][0]["id"] == value.id
        cli = subprocess.run(
            [sys.executable, "-m", "syvrio", "topics", "--config", str(config)],
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
        assert cli.returncode == 0, cli.stderr
        assert "habits" in cli.stdout
        # 首次 /api/health 会冷加载模型能力元数据（测试端点是黑洞地址，探测可能数秒），
        # 这里验证的是访问控制与 static_ready，不是响应时延，故放宽超时避免偶发 ReadTimeout。
        with httpx.Client(trust_env=False, timeout=30) as http:
            assert http.post(first.base + "/api/resident/status", json={}).status_code == 403
            assert http.get(first.base + "/").status_code == 404
            assert http.get(first.base + "/api/health").json()["static_ready"] is False
        from fastapi.testclient import TestClient

        from syvrio.clients.web.gateway import create_gateway

        assets = tmp_path / "static"
        assets.mkdir()
        with TestClient(
            create_gateway(first.base, "127.0.0.1", static_dir=assets), base_url="http://127.0.0.1"
        ) as web:
            assert web.get("/").json()["error"]["code"] == "assets_missing"
            assert web.get("/api/health").json()["static_ready"] is False
            (assets / "index.html").write_text(
                "<html>Local browser bundle</html>", encoding="utf-8"
            )
            (assets / "app.js").write_text("export {}", encoding="utf-8")
            assert (
                web.get("/").text
                == web.get("/sessions/example").text
                == "<html>Local browser bundle</html>"
            )
            assert web.get("/app.js").text == "export {}"
            assert web.head("/app.js").status_code == 200
            assert web.get("/app.js", headers={"Host": "untrusted.invalid"}).status_code == 403
            assert web.get("/api/missing").status_code == 404
            assert "/api/health" in web.get("/openapi.json").json()["paths"]
            assert web.get("/api/health").json()["static_ready"] is True
            assert (
                web.post(
                    "/api/resident/shutdown", json={}, headers={"X-Syvrio-Token": first.token}
                ).status_code
                == 404
            )
            assert (
                web.post(
                    "/api/sessions", headers={"Origin": "http://untrusted.invalid"}
                ).status_code
                == 403
            )

        async def review():
            async with Client(build_server(client=second)) as mcp:
                result = await mcp.call_tool("read_topic", {"topic": "habits"})
                assert result.data["entries"][0]["id"] == value.id

        asyncio.run(review())

        # 不同 Runtime 各有独立的锁，但访问同一物理 Vault 时仍须获取同一把系统锁。
        other = tmp_path / "other-runtime"
        check = subprocess.run(
            [
                sys.executable,
                "-c",
                "from syvrio.backend.infra.system.endpoint import client_paths; from syvrio.backend.infra.system.lease import BackendLease;"
                "from pathlib import Path; import sys; p=client_paths(Path(sys.argv[1])); BackendLease(p).acquire()",
                str(config),
            ],
            env={**os.environ, "SYVRIO_RUNTIME": str(other)},
            capture_output=True,
            timeout=30,
        )
        assert check.returncode != 0 and b"LockTimeout" in check.stderr
    finally:
        first.call("shutdown")


def test_terminal_reloads_saved_state_when_a_stream_is_no_longer_available(resident_backend):
    owner, client = resident_backend
    sid = owner._sessions.create().id

    async def revisit():
        ui = ResidentChatApp(client, sid)
        async with ui.run_test():
            ui._ask_active = True
            ui._active_id = 987654
            await ui._receive({"turn_id": ui._active_id}, ui._version)
            assert ui.sid == sid and not ui._ask_active and ui._active_id is None

    asyncio.run(revisit())


@pytest.mark.parametrize("lose_receipt", [False, True])
def test_terminal_update_requires_confirmation_for_the_checked_version(
    resident_backend, monkeypatch, lose_receipt
):
    from textual.widgets import Button, ListView, Static

    from syvrio.clients.tui.screens.update import UpdateScreen
    from syvrio.clients.tui.widgets import PickScreen

    _, client = resident_backend
    original = client.request
    requests = []

    def request(method, path, **values):
        if path == "/api/update":
            requests.append((method, values.get("json")))
            if method == "GET":
                return {
                    "current": "1.0.0",
                    "latest": "1.1.0",
                    "managed": True,
                    "available": True,
                    "state": "idle",
                    "message": "",
                }
            if lose_receipt:
                raise httpx.ReadError("Disconnected after the update was accepted")
            return {"state": "running", "message": "Installation started"}
        if path == "/api/update/status":
            assert method == "GET"
            return {"state": "completed", "message": "Installation completed"}
        return original(method, path, **values)

    monkeypatch.setattr(client, "request", request)

    async def install():
        ui = ResidentChatApp(client)
        async with ui.run_test() as pilot:
            await ui._command("/update")
            await pilot.pause()
            screen = ui.screen
            assert isinstance(screen, UpdateScreen)
            install_button = screen.query_one("#update-install", Button)
            assert not install_button.disabled
            # 连续两次打开确认框，跳过按钮动画自带的防连点时间。
            install_button.active_effect_duration = 0
            await pilot.click("#update-install")
            assert isinstance(ui.screen, PickScreen)
            # 初始高亮在列表挂载时建立，点击回执可能先于该帧到达。
            await pilot.pause()
            assert ui.screen.query_one("#pick-list", ListView).index == 0
            await pilot.press("enter")
            await pilot.pause()
            assert ui.screen is screen and requests == [("GET", None)]
            await pilot.click("#update-install")
            await pilot.pause()
            assert isinstance(ui.screen, PickScreen)
            assert ui.screen.query_one("#pick-list", ListView).index == 0
            await pilot.press("down", "enter")
            await pilot.pause()
            assert screen.query_one("#update-install", Button).disabled
            async with asyncio.timeout(6):
                status = screen.query_one("#update-status", Static)
                while "Installation completed" not in str(status.render()):
                    await asyncio.sleep(0.05)
            assert requests == [("GET", None), ("POST", {"version": "1.1.0", "confirmed": True})]

    asyncio.run(install())


def test_terminal_update_shows_saved_result_when_pypi_is_unavailable(resident_backend, monkeypatch):
    from textual.widgets import Button, Static

    _, client = resident_backend
    original = client.request

    def request(method, path, **values):
        if path == "/api/update":
            assert method == "GET"
            raise ValueError("PyPI unavailable")
        if path == "/api/update/status":
            assert method == "GET"
            return {"state": "completed", "message": "Updated Syvrio 1.0.0 → 1.1.0."}
        return original(method, path, **values)

    monkeypatch.setattr(client, "request", request)

    async def reopen():
        ui = ResidentChatApp(client)
        async with ui.run_test() as pilot:
            await ui._command("/update")
            await pilot.pause()
            assert "PyPI unavailable" in str(
                ui.screen.query_one("#update-version", Static).render()
            )
            assert "Updated Syvrio 1.0.0 → 1.1.0." in str(
                ui.screen.query_one("#update-status", Static).render()
            )
            assert ui.screen.query_one("#update-install", Button).disabled

    asyncio.run(reopen())


def test_terminal_displays_download_bytes_then_clears_meter(resident_backend, monkeypatch):
    from textual.widgets import ProgressBar, Static

    _, client = resident_backend
    original = client.request
    downloading = {
        "state": "running",
        "message": "Downloading wheel",
        "progress": {
            "stage": "download",
            "message": "Downloading wheel",
            "downloaded": 2,
            "total": 8,
        },
    }

    def request(method, path, **values):
        if path == "/api/update":
            return {
                **downloading,
                "current": "1.0.0",
                "latest": "1.1.0",
                "managed": True,
                "available": True,
            }
        if path == "/api/update/status":
            return downloading
        return original(method, path, **values)

    monkeypatch.setattr(client, "request", request)

    async def run():
        ui = ResidentChatApp(client)
        async with ui.run_test() as pilot:
            await ui._command("/update")
            await pilot.pause()
            meter = ui.screen.query_one("#update-progress", ProgressBar)
            assert meter.display and (meter.progress, meter.total) == (2, 8)
            assert "25%" in str(ui.screen.query_one("#update-status", Static).render())
            downloading.clear()
            downloading.update(state="completed", message="Update complete")
            async with asyncio.timeout(5):
                while meter.display:
                    await asyncio.sleep(0.05)
            assert "Update complete" in str(ui.screen.query_one("#update-status", Static).render())

    asyncio.run(run())


@pytest.mark.parametrize("available,managed", [(True, False), (False, True)])
def test_terminal_update_shows_read_only_status(resident_backend, monkeypatch, available, managed):
    from textual.widgets import Button, Static

    _, client = resident_backend
    original = client.request

    def request(method, path, **values):
        if path == "/api/update":
            assert method == "GET"
            return {
                "current": "1.0.0",
                "latest": "1.1.0" if available else "1.0.0",
                "managed": managed,
                "available": available,
                "state": "idle",
                "message": "",
            }
        return original(method, path, **values)

    monkeypatch.setattr(client, "request", request)

    async def check():
        ui = ResidentChatApp(client)
        async with ui.run_test() as pilot:
            await ui._command("/update")
            await pilot.pause()
            assert ui.screen.query_one("#update-install", Button).disabled
            status = str(ui.screen.query_one("#update-status", Static).render())
            assert ("package manager" if available else "No newer stable release") in status
            await pilot.press("escape")
            assert len(ui.screen_stack) == 1

    asyncio.run(check())


async def test_enter_during_session_switch_keeps_original_draft_and_upload(
    resident_backend, monkeypatch, tmp_path
):
    from textual.widgets import Input

    owner, client = resident_backend
    first, other = owner._sessions.create().id, owner._sessions.create().id
    ui = ResidentChatApp(client, first)
    async with ui.run_test() as pilot:
        field = ui.query_one("#input", Input)
        started, release = asyncio.Event(), asyncio.Event()
        original = ui._request

        async def delayed(method, path, **values):
            if path == f"/api/sessions/{other}/switch":
                started.set()
                await release.wait()
            return await original(method, path, **values)

        monkeypatch.setattr(ui, "_request", delayed)
        switch = asyncio.create_task(ui._select(other))
        try:
            await asyncio.wait_for(started.wait(), 3)
            field.value = "Draft for the first conversation"
            files = (tmp_path / "notes.txt",)
            ui._uploads[first] = files
            await pilot.press("enter")
        finally:
            release.set()
            await switch
        await ui.workers.wait_for_complete()
        assert ui.sid == other and field.value == "" and not ui._uploads.get(other)
        assert not owner._sessions.load(first).messages and not owner._sessions.load(other).messages
        await ui._select(first)
        assert field.value == "Draft for the first conversation" and ui._uploads[first] == files


@pytest.mark.parametrize("accepted_first", [True, False])
async def test_second_blank_view_delivery_recovers_first_receipt_without_changing_its_signature(
    resident_backend, monkeypatch, accepted_first
):
    from textual.widgets import Input

    owner, client = resident_backend
    submit = client.submit
    entered, release = Event(), Event()
    calls = []

    def uncertain(text, sid, files, *, submission_id):
        calls.append((text, sid, submission_id))
        if len(calls) == 1:
            if accepted_first:
                submit(text, sid, files, submission_id=submission_id)
            entered.set()
            release.wait(30)
            raise httpx.ReadError("Synthetic lost receipt")
        return submit(text, sid, files, submission_id=submission_id)

    monkeypatch.setattr(client, "submit", uncertain)
    ui = ResidentChatApp(client)
    async with ui.run_test() as pilot:
        field = ui.query_one("#input", Input)
        field.value = "First message"
        try:
            await pilot.press("enter")
            assert await asyncio.to_thread(entered.wait, 10)
            field.value = "Second message"
            await pilot.press("enter")
            field.value = "Still typing"
        finally:
            release.set()
        # 流式显示任务在切换回合时会正常取消，只等待属于这两条消息的投递。
        expected_pending = (
            ["First message"] if accepted_first else ["First message", "Second message"]
        )
        async with asyncio.timeout(20):
            while (
                ui._submitting.locked()
                or [item.text for item in ui._unsent] != expected_pending
                or (accepted_first and len(calls) < 2)
            ):
                await pilot.pause(0.05)
        if accepted_first:
            assert ui.sid and [row[:2] for row in calls] == [
                ("First message", None),
                ("Second message", ui.sid),
            ]
            # 换到新的空白页不会误取前一个会话的投递；回到原会话才可重试。
            origin = ui.sid
            await ui._command("/new")
            assert ui.sid is None
            ui.action_retry_delivery()
            await pilot.pause()
            assert len(calls) == 2
            await ui._select(origin)
        else:
            assert not ui.sid and len(calls) == 1

        await pilot.press("ctrl+r")
        async with asyncio.timeout(20):
            while ui._unsent or ui._submitting.locked() or not ui.sid:
                await pilot.pause(0.05)
        assert ui.sid and field.value == "Still typing"
        first = [row for row in calls if row[0] == "First message"]
        assert first == [first[0], first[0]] and first[0][1] is None
        assert [row[1] for row in calls if row[0] == "Second message"] == [ui.sid]
        async with asyncio.timeout(15):
            while owner._sessions.load_snapshot(ui.sid).user_texts() != [
                "First message",
                "Second message",
            ]:
                await pilot.pause(0.05)


async def test_terminal_expands_saved_tool_result(resident_backend):
    from textual.widgets import Static

    from syvrio.clients.tui.resident import HistoryToolResult

    owner, client = resident_backend
    session = owner._sessions.create()
    content = "工具结果" * 200 + "End of result."
    owner._sessions.append(
        session, {"type": "tool", "name": "read_file", "id": "tool-text", "content": content}
    )
    ui = ResidentChatApp(client, session.id)
    async with ui.run_test() as pilot:
        panel = ui.query_one(HistoryToolResult)
        assert panel.collapsed and panel.query_one(Static).content != content
        panel.collapsed = False
        async with asyncio.timeout(5):
            while not panel._loaded:
                await pilot.pause(0.02)
        assert panel._body.content == content


def test_terminal_reconciles_a_lost_switch_reply_without_touching_the_new_draft(
    resident_backend, monkeypatch
):
    from textual.widgets import Input

    owner, client = resident_backend
    first, other = owner._sessions.create().id, owner._sessions.create().id

    async def revisit():
        ui = ResidentChatApp(client, first)
        async with ui.run_test():
            field = ui.query_one("#input", Input)
            field.value = "unsent in first"
            ui._active_id = 91
            started, release = asyncio.Event(), asyncio.Event()
            original = ui._request

            async def hold_insert(method, path, **values):
                if path != "/api/chat/insert":
                    return await original(method, path, **values)
                assert values["json"] == {
                    "turn_id": 91,
                    "session_id": first,
                    "message": "unsent in first",
                }
                started.set()
                await release.wait()

            monkeypatch.setattr(ui, "_request", hold_insert)
            pending = []
            monkeypatch.setattr(
                ui, "_run_request", lambda coro: pending.append(asyncio.create_task(coro))
            )
            await ui.action_insert_message()
            await asyncio.wait_for(started.wait(), 2)
            try:
                await original("POST", f"/api/sessions/{other}/switch")
                await ui._poll(force=True)
                assert ui.sid == other and ui._active_id is None
                assert field.value == ""
                field.value = "unsent in first"
            finally:
                release.set()
                await pending[0]
            assert field.value == "unsent in first"
            await ui._select(first)
            assert field.value == ""
            await ui._select(other)
            assert field.value == "unsent in first"

    asyncio.run(revisit())


class PausingModel:
    def __init__(self):
        self.entered = Event()
        self.release = Event()
        self.lines = []

    def chat(self, messages, tools, on_delta=None, cancel=None, *, on_reasoning=None):
        latest = next(item["content"] for item in reversed(messages) if item["role"] == "user")
        self.lines.append(latest)
        if len(self.lines) == 1:
            self.entered.set()
            assert self.release.wait(45)
        if on_delta:
            on_delta("answer")
        return AssistantTurn(content="answer")


def test_shared_fifo_replay_disconnect_and_textual_pilot(tmp_path, monkeypatch):
    import socket

    import uvicorn

    monkeypatch.setenv("SYVRIO_RUNTIME", str(tmp_path / "runtime"))
    monkeypatch.setenv("SYVRIO_VAULT", str(tmp_path / "vault"))
    cfg = configuration(tmp_path)
    from syvrio.backend.infra.config import load_config

    paths = client_paths(cfg)
    service = MemoryService(load_config(cfg), config_path=cfg)
    model = PausingModel()
    owner = WebBackend(service=service)
    owner._runtime.model = model
    app = create_app(owner, resident_token="local-test-credential")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, access_log=False))
    thread = Thread(target=server.run, kwargs={"sockets": [sock]})
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started
        publish(paths, port, "local-test-credential")
        alice, bob = ResidentClient(cfg), ResidentClient(cfg)
        first = alice.submit("first", None)
        sid = first["session_id"]
        assert model.entered.wait(10)
        bob.request("POST", f"/api/sessions/{sid}/switch")
        second = bob.submit("second", sid)
        third = alice.submit("third", sid)
        reader = bob.events(first["turn_id"])
        event = next(reader)
        reader.close()
        assert event["type"] == "start"
        alice.request("POST", "/api/view/disconnect")
        assert [item["turn_id"] for item in bob.request("GET", "/api/chat/queue")["waiting"]] == [
            second["turn_id"],
            third["turn_id"],
        ]
        assert owner.conversation.active_turn_id == first["turn_id"]
        assert [item.line for item in owner.conversation.queue_snapshot().items] == [
            "second",
            "third",
        ]
        other = ResidentClient(cfg)
        sibling = other.submit("other session", None)
        assert sibling["session_id"] != sid
        assert list(other.events(sibling["turn_id"]))[-1]["type"] == "done"

        admitted = Event()
        original_insert = owner._conversation.insert_message

        def record_insert(*args, **kwargs):
            result = original_insert(*args, **kwargs)
            if result is not None:
                admitted.set()
            return result

        monkeypatch.setattr(owner._conversation, "insert_message", record_insert)
        from textual.widgets import Input, TextArea

        async def insert_pilot():
            ui = ResidentChatApp(ResidentClient(cfg), sid)
            async with ui.run_test() as keyboard:
                for _ in range(60):
                    await keyboard.pause(0.05)
                    if ui._active_id == first["turn_id"]:
                        break
                assert ui._active_id == first["turn_id"]
                field = ui.query_one("#input", Input)
                await ui._select(sibling["session_id"])
                assert ui.sid == sibling["session_id"] and ui._active_id is None
                await ui._command("/new")
                assert ui.sid is None
                await ui._select(sid)
                assert ui._active_id == first["turn_id"]
                field.value = "/context 62000"
                await keyboard.press("enter")
                for _ in range(60):
                    await keyboard.pause(0.05)
                    if service.config.chat.context_window == 62000:
                        break
                assert service.config.chat.context_window == 62000
                assert ui._active_id == first["turn_id"]
                field.value = "supplement"
                await keyboard.press("ctrl+enter")
                assert await asyncio.to_thread(admitted.wait, 5)
                model.release.set()
                for _ in range(60):
                    await keyboard.pause(0.05)
                    if not field.value:
                        break
                assert not field.value

        asyncio.run(insert_pilot())
        assert list(bob.events(first["turn_id"], after=event["seq"]))[-1]["type"] == "done"
        assert list(bob.events(third["turn_id"]))[-1]["type"] == "done"
        assert [line.splitlines()[-1] for line in model.lines] == [
            "first",
            "other session",
            "supplement",
            "third",
        ]
        assert owner._sessions.load_snapshot(sid).user_texts()[-2:] == ["second", "third"]
        assert list(bob.events(first["turn_id"]))[0]["seq"] == 1

        async def pilot():
            ui = ResidentChatApp(ResidentClient(cfg), sid)
            async with ui.run_test() as pilot:
                await pilot.pause()
                assert ui.sid == sid
                ui.query_one("#input", Input).value = "/undo"
                await pilot.press("enter")
                from syvrio.clients.tui.widgets import PickScreen

                for _ in range(80):
                    await pilot.pause(0.05)
                    if isinstance(ui.screen, PickScreen):
                        break
                assert isinstance(ui.screen, PickScreen)
                await pilot.press("down", "enter")
                for _ in range(80):
                    await pilot.pause(0.05)
                    if ui.query_one("#input", Input).value == "second\n\nthird":
                        break
                assert ui.query_one("#input", Input).value == "second\n\nthird"
                ui.query_one("#input", Input).value = "/import"
                await pilot.press("enter")
                from syvrio.clients.tui.screens.attachments import AttachmentScreen

                for _ in range(50):
                    await pilot.pause(0.05)
                    if isinstance(ui.screen, AttachmentScreen) and list(ui.screen.query(TextArea)):
                        break
                assert isinstance(ui.screen, AttachmentScreen)
                files = [tmp_path / "local-one.txt", tmp_path / "local-two.txt"]
                for path in files:
                    path.write_text(path.stem, encoding="utf-8")
                renamed = tmp_path / "renamed.txt"
                renamed.write_bytes(files[0].read_bytes())
                ui.screen.query_one(TextArea).text = "\n".join(map(str, [*files, renamed]))
                await pilot.pause()
                assert await pilot.click("#attach-selected")
                for _ in range(60):
                    await pilot.pause(0.05)
                    if ui._uploads.get(sid):
                        break
                assert ui._uploads[sid] == tuple(files)

        asyncio.run(pilot())
        history = bob.request("GET", f"/api/sessions/{sid}")
        assert [r["content"] for r in history["items"] if r["role"] == "user"] == [
            "first",
            "supplement",
        ]
    finally:
        model.release.set()
        server.should_exit = True
        thread.join(timeout=15)
        sock.close()
        assert not thread.is_alive()


@pytest.mark.parametrize(
    "payload",
    [
        {"error": "plain string"},
        {"error": {"code": 500, "message": "bad"}},
        {"error": {"code": "http_error"}},
        {"detail": "missing"},
        ["bad"],
    ],
)
def test_resident_error_check_falls_back_to_http_status_for_malformed_body(payload):
    request = httpx.Request("GET", "http://127.0.0.1:1/api/health")
    response = httpx.Response(401, json=payload, request=request)
    with pytest.raises(httpx.HTTPStatusError):
        ResidentClient._check(response)


def test_resident_error_check_falls_back_to_http_status_for_non_json_body():
    request = httpx.Request("GET", "http://127.0.0.1:1/api/health")
    response = httpx.Response(403, text="forbidden", request=request)
    with pytest.raises(httpx.HTTPStatusError):
        ResidentClient._check(response)


def test_resident_client_rediscovers_and_retries_once_on_auth_error(tmp_path, monkeypatch):
    from syvrio.backend.entries.local import client as local_client_module

    calls = []

    def handler(request):
        calls.append((str(request.url), request.headers.get("x-syvrio-token")))
        if request.headers.get("x-syvrio-token") == "old-token":
            return httpx.Response(
                401, json={"error": {"code": "http_error", "message": "bad token"}}
            )
        return httpx.Response(200, json={"ok": True})

    real_client = local_client_module.httpx.Client

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(local_client_module.httpx, "Client", fake_client)
    client = ResidentClient.from_endpoint(("http://old.invalid", "old-token"))
    client.paths = tmp_path

    def rediscover():
        client._endpoint = ("http://new.invalid", "new-token")
        return True

    monkeypatch.setattr(client, "rediscover", rediscover)
    assert client.request("GET", "/api/health") == {"ok": True}
    assert calls == [
        ("http://old.invalid/api/health", "old-token"),
        ("http://new.invalid/api/health", "new-token"),
    ]


def test_resident_client_does_not_retry_auth_error_when_endpoint_is_unchanged(
    tmp_path, monkeypatch
):
    from syvrio.backend.entries.local import client as local_client_module
    from syvrio.backend.entries.local.client import ResidentRequestError

    calls = []

    def handler(request):
        calls.append(request.headers.get("x-syvrio-token"))
        return httpx.Response(401, json={"error": {"code": "http_error", "message": "bad token"}})

    real_client = local_client_module.httpx.Client

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(local_client_module.httpx, "Client", fake_client)
    client = ResidentClient.from_endpoint(("http://same.invalid", "old-token"))
    client.paths = tmp_path
    monkeypatch.setattr(client, "rediscover", lambda: True)
    with pytest.raises(ResidentRequestError):
        client.request("GET", "/api/health")
    assert calls == ["old-token"]


def test_resident_client_rediscovers_and_retries_once_on_transport_error(tmp_path, monkeypatch):
    from syvrio.backend.entries.local import client as local_client_module

    calls = []

    def handler(request):
        calls.append(request.headers.get("x-syvrio-token"))
        if request.headers.get("x-syvrio-token") == "old-token":
            raise httpx.ConnectError("backend restarted", request=request)
        return httpx.Response(200, json={"ok": True})

    real_client = local_client_module.httpx.Client

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(local_client_module.httpx, "Client", fake_client)
    client = ResidentClient.from_endpoint(("http://old.invalid", "old-token"))
    client.paths = tmp_path

    def rediscover():
        client._endpoint = ("http://new.invalid", "new-token")
        return True

    monkeypatch.setattr(client, "rediscover", rediscover)
    assert client.request_text("GET", "/api/health") == '{"ok":true}'
    assert calls == ["old-token", "new-token"]


def test_resident_client_transport_retry_is_bounded_to_one_attempt(tmp_path, monkeypatch):
    from syvrio.backend.entries.local import client as local_client_module

    calls = []

    def handler(request):
        calls.append(request.headers.get("x-syvrio-token"))
        raise httpx.ConnectError("backend down", request=request)

    real_client = local_client_module.httpx.Client

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(local_client_module.httpx, "Client", fake_client)
    client = ResidentClient.from_endpoint(("http://old.invalid", "old-token"))
    client.paths = tmp_path

    def rediscover():
        client._endpoint = (client.base, "new-token")
        return True

    monkeypatch.setattr(client, "rediscover", rediscover)
    with pytest.raises(httpx.TransportError):
        client.request("GET", "/api/health")
    assert calls == ["old-token", "new-token"]
