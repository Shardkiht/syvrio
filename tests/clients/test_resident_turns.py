"""常驻终端的输入、流式阅读、思考面板及 Git 确认交互。"""

from __future__ import annotations

import asyncio
import time

import pytest
from textual.widgets import Input, Static

from syvrio.clients.tui.resident import ResidentChatApp

pytestmark = pytest.mark.ui


async def wait_for_ui(pilot, ready, timeout=30):
    deadline = time.monotonic() + timeout
    while not ready() and time.monotonic() < deadline:
        await pilot.pause(0.025)
    assert ready()


@pytest.mark.parametrize("switch_sessions", [False, True], ids=["same-session", "switched-session"])
async def test_undo_preserves_edited_draft_until_the_field_is_empty(
    resident_backend, monkeypatch, switch_sessions
):
    owner, client = resident_backend
    session = owner._sessions.create()
    other = owner._sessions.create() if switch_sessions else None
    owner._sessions.append(
        session, {"id": "latest", "type": "message", "role": "user", "content": "Original message"}
    )
    app = ResidentChatApp(client, session.id)
    async with app.run_test() as pilot:
        received, release = asyncio.Event(), asyncio.Event()
        original = app._request

        async def delay_response(method, path, **kwargs):
            result = await original(method, path, **kwargs)
            if (
                path == "/api/commands"
                and kwargs["json"]["line"] == "/undo"
                and kwargs["json"].get("confirmed")
            ):
                assert result["data"]["restored"] == "Original message"
                received.set()
                await release.wait()
            return result

        monkeypatch.setattr(app, "_request", delay_response)
        field = app.query_one("#input", Input)
        await pilot.click("#undo-turn")
        from syvrio.clients.tui.widgets import PickScreen

        await wait_for_ui(pilot, lambda: isinstance(app.screen, PickScreen))
        await pilot.press("down", "enter")
        try:
            await asyncio.wait_for(received.wait(), 15)
            if other:
                await app._select(other.id)
            field.value = "New draft"
        finally:
            release.set()
        await app.workers.wait_for_complete()
        assert field.value == "New draft"
        if other:
            await app._select(session.id)
            await wait_for_ui(pilot, lambda: field.value == "Original message")
            await app._select(other.id)
            assert field.value == "New draft"
            return
        field.value = ""
        await wait_for_ui(pilot, lambda: field.value == "Original message")


async def test_busy_new_session_is_queued_until_idle(layout_app, monkeypatch):
    from syvrio.backend.entries.http.models import HealthResponse

    app = layout_app
    routes = {
        ("GET", "/api/health"): HealthResponse(
            version="test", provider="local", model="test"
        ).model_dump(mode="json"),
        ("GET", "/api/sessions"): {"items": []},
        ("GET", "/api/chat/queue"): {
            "session_id": None,
            "revision": 0,
            "waiting": [],
            "active": None,
        },
        ("POST", "/api/view/disconnect"): {},
    }

    def request(method, path, **kwargs):
        if path == "/api/commands":
            return {"status": "busy", "message": "busy", "data": None}
        return routes[(method, path)]

    monkeypatch.setattr(app.client, "request", request)
    async with app.run_test():
        app._active_id = 1
        await app._command("/new")
        assert app._queued_command == "/new"
        app._active_id = None
        app._flush_queued_command()
        assert app._queued_command is None


async def test_ctrl_d_guard_excludes_waiting_items_and_refreshes_queue(layout_app):
    from syvrio.clients.tui.resident import UnsentMessage

    app = layout_app
    async with app.run_test() as pilot:
        # 空队列时 check_action 返回 False，不抢占正常输入框 Ctrl+D。
        assert app.check_action("discard_delivery", ()) is False

        waiting_item = UnsentMessage(
            "w1", app._submission_view, "waiting", (), waiting_for_session=True
        )
        app._unsent.append(waiting_item)
        assert app.check_action("discard_delivery", ()) is False
        app.action_discard_delivery()
        assert app._unsent == [waiting_item]

        failed_item = UnsentMessage("f1", app._submission_view, "failed text", ())
        app._unsent.append(failed_item)
        app._refresh_send_queue()
        assert app.check_action("discard_delivery", ()) is True
        async with app._submitting:
            assert app.check_action("discard_delivery", ()) is False

        app.action_discard_delivery()
        await pilot.pause()
        assert app._unsent == [waiting_item]
        assert "failed text" not in str(app.query_one("#send-queue", Static).content)


async def test_tui_commands_guard_stale_busy_flush_and_unknown_refill(layout_app, monkeypatch):
    from textual.widgets import Input

    app = layout_app
    sent: list[str] = []

    async def fake_request(method, path, **kwargs):
        if path == "/api/commands":
            line = kwargs["json"]["line"]
            if line == "/new":
                app._version += 1  # 模拟响应返回前已切换会话
                return {"status": "busy", "message": "", "data": None}
            if line == "/bogus":
                return {"status": "unknown", "message": "Unknown command", "data": None}
        return {"items": []}

    monkeypatch.setattr(app, "_request", fake_request)
    async with app.run_test():
        # 会话切换后的迟到 busy 不得误排队 /new。
        await app._command("/new")
        assert app._queued_command is None

        # _flush_queued_command 在有 waiting 或 _ask_active 时不刷屏提交；_bind 切会话时清空。
        monkeypatch.setattr(app, "_submit_command", lambda line: sent.append(line))
        app._queued_command = "/new"
        app._waiting = [{"turn_id": 1, "text": "queued"}]
        app._flush_queued_command()
        assert app._queued_command == "/new" and sent == []
        app._waiting = []
        app._ask_active = True
        app._flush_queued_command()
        assert app._queued_command == "/new" and sent == []
        app._bind("other-session")
        assert app._queued_command is None

        # status == "unknown" 仅在主屏且输入框为空时回填，不覆盖用户正在输入的新内容。
        field = app.query_one("#input", Input)
        field.value = "new user draft"
        await app._command("/bogus")
        assert field.value == "new user draft"
        field.value = ""
        await app._command("/bogus")
        assert field.value == "/bogus"


async def test_blank_session_queue_error_keeps_delivery_discardable(layout_app, monkeypatch):
    import httpx

    from syvrio.clients.tui.resident import UnsentMessage

    app = layout_app
    notices: list[str] = []
    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notices.append(message))
    async with app.run_test():
        first = UnsentMessage(
            "first", app._submission_view, "first", (), attempted=True, reconnect=True
        )
        second = UnsentMessage("second", app._submission_view, "second", ())
        app._unsent.append(first)

        async def fail_queue(method, path, **kwargs):
            raise httpx.ConnectError("queue unavailable")

        monkeypatch.setattr(app, "_request", fail_queue)
        with pytest.raises(httpx.ConnectError):
            await app._send(second, app._version)
        assert second.reconnect is True
        assert second.waiting_for_session is False
        assert second in app._unsent
        assert any("retained" in message for message in notices)
        assert app.check_action("discard_delivery", ()) is True


async def test_discarding_unconfirmed_first_delivery_releases_waiting_item(layout_app):
    from syvrio.clients.tui.resident import UnsentMessage

    app = layout_app
    async with app.run_test() as pilot:
        first = UnsentMessage(
            "first", app._submission_view, "first", (), attempted=True, reconnect=True
        )
        second = UnsentMessage(
            "second", app._submission_view, "second", (), waiting_for_session=True
        )
        app._unsent.extend([first, second])
        app._refresh_send_queue()
        assert app.check_action("discard_delivery", ()) is True
        app.action_discard_delivery()
        await pilot.pause()
        assert app._unsent == [second]
        assert second.waiting_for_session is False
        assert app.check_action("discard_delivery", ()) is True
        app.action_discard_delivery()
        assert app._unsent == []
