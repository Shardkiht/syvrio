"""常驻终端的输入、流式阅读、思考面板及 Git 确认交互。"""

from __future__ import annotations

import asyncio
import time

import pytest
from textual.geometry import Offset
from textual.widgets import Button, Input, Static

from syvrio.clients.tui.input import BarInput
from syvrio.clients.tui.resident import ResidentChatApp
from syvrio.clients.tui.thinking import ThinkingPanel, ThinkingText

pytestmark = pytest.mark.ui


async def wait_for_ui(pilot, ready, timeout=30):
    deadline = time.monotonic() + timeout
    while not ready() and time.monotonic() < deadline:
        await pilot.pause(0.025)
    assert ready()


async def test_native_cursor_position_refreshed_on_resize(layout_app, monkeypatch):
    # 回归：布局变化（折叠侧栏/缩放）后 App 回放的是旧光标坐标，必须重算。
    app = layout_app
    writes: list[str] = []
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        widget = app.query_one("#input", BarInput)
        monkeypatch.setattr(app._driver, "write", writes.append)
        monkeypatch.setattr(BarInput, "_uses_native_cursor", property(lambda self: True))
        app.cursor_position = Offset(0, 0)
        widget._show_native_cursor()
        position = widget.cursor_screen_offset
        assert app.cursor_position == position
        assert writes[-2:] == [f"\x1b[{position.y + 1};{position.x + 1}H", "\x1b[5 q\x1b[?25h"]
        app.cursor_position = Offset(0, 0)  # 模拟布局变化后未刷新的旧坐标
        widget.on_resize()
        assert app.cursor_position == widget.cursor_screen_offset


@pytest.mark.parametrize(
    "value, position, cells",
    [
        ("", 0, 0),
        ("搜索下", 3, 6),
        ("搜索下 ", 4, 7),
        ("a你b", 3, 4),
        ("a你b", 1, 1),
        ("a你b", 2, 3),
    ],
)
async def test_input_caret_matches_insertion_cell(layout_app, value, position, cells):
    app = layout_app
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        widget = app.query_one("#input", BarInput)
        widget.value = value
        widget.cursor_position = position
        await pilot.pause()
        assert (
            widget.cursor_screen_offset.x
            == widget.content_region.x + cells - widget.scroll_offset.x
        )
        assert widget.cursor_screen_offset.y == widget.content_region.y
        assert app.cursor_position == widget.cursor_screen_offset
        assert widget.value == value


@pytest.mark.parametrize("chunk", ["ab cd", "中文混排a"])
async def test_native_input_caret_follows_horizontal_scroll(layout_app, monkeypatch, chunk):
    from rich.cells import cell_len

    monkeypatch.setattr(BarInput, "_uses_native_cursor", property(lambda self: True))
    app = layout_app
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        widget = app.query_one("#input", BarInput)
        value = chunk * 30 + "尾"

        def assert_caret():
            region = widget.content_region
            cells = cell_len(widget.value[: widget.cursor_position])
            assert app.cursor_position == Offset(
                region.x + cells - widget.scroll_offset.x, region.y
            )
            assert region.x <= app.cursor_position.x < region.right

        widget.insert_text_at_cursor(value)
        await pilot.pause()
        assert widget.value == value
        assert widget.scroll_offset.x > 0
        assert_caret()

        await pilot.press("home")
        assert widget.scroll_offset.x == 0
        assert_caret()

        await pilot.press("end", "left")
        await wait_for_ui(pilot, lambda: widget.scroll_offset.x > 0)
        assert_caret()

        await pilot.press("backspace")
        assert widget.value == value[:-2] + "尾"
        assert_caret()

        await pilot.press("end")
        await pilot.resize_terminal(62, 24)
        assert widget.scroll_offset.x > 0
        assert_caret()


@pytest.mark.parametrize("size", [(50, 24), (120, 40)])
async def test_home_has_full_project_wordmark(layout_app, size):
    from rich.cells import cell_len

    from syvrio.clients.tui.widgets import HomePanel

    app = layout_app
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        logo = app.query_one(".welcome-wordmark", Static)
        for _ in range(30):
            if logo.region.height == (
                1 if app.query_one(HomePanel).size.width < HomePanel.wordmark_width() else 7
            ):
                break
            await pilot.pause(0.02)
        assert logo.region.height == (
            1 if app.query_one(HomePanel).size.width < HomePanel.wordmark_width() else 7
        )
        assert abs(logo.region.center[0] - app.query_one(HomePanel).region.center[0]) <= 1
        assert logo.region.bottom <= app.query_one("#input").region.y
        assert len(app.query_one(HomePanel).children) == 2
        assert not app.query("#home-overview, #home-recents, .home-prompt")
        wordmark = HomePanel.wordmark()
        lines = wordmark.plain.splitlines()
        assert len(lines) == 7
        assert all(cell_len(line) == HomePanel.wordmark_width() for line in lines)
        assert sum(line.count("·") for line in lines[4:]) >= 4
        assert "╲" in lines[4] and "╱" in lines[4]
        assert "╲╱" in lines[6]
        assert any(span.style == "#6CB6FF" for span in wordmark.spans)
        assert not app.query_one("#sidebar").display


async def test_mouse_drag_in_chat_keeps_input_caret_stable(layout_app):
    from textual.color import Color

    app = layout_app
    async with app.run_test(size=(100, 30)) as pilot:
        app.add_user_turn("Synthetic question")
        app.add_assistant_turn("Synthetic selectable reply", "12:00")
        await pilot.pause()
        await pilot.pause()
        widget = app.query_one("#input", BarInput)
        widget.value = "draft text"
        widget.cursor_position = 3
        assert app.query_one(".bubble").styles.border_left[1] == Color.parse("#6cb6ff")
        reply = app.query_one(".reply")
        await pilot.mouse_down(reply, offset=(1, 0))
        assert widget._cursor_suspended
        assert app.query_one("#chat").selecting
        await pilot.hover(reply, offset=(12, 0))
        await pilot.mouse_up(reply, offset=(12, 0))
        assert not app.query_one("#chat").selecting
        assert widget.value == "draft text" and widget.cursor_position == 3
        assert app.screen.selections
        await pilot.press("x")
        assert not widget._cursor_suspended


async def test_selected_stream_text_stays_copyable_until_input_clicked(layout_app):
    from textual.selection import SELECT_ALL

    app = layout_app
    async with app.run_test(size=(100, 24)) as pilot:
        app.add_user_turn("Synthetic question")
        app._show_event({"type": "content_delta", "text": "Original **selected** text"})
        await pilot.pause()
        await pilot.pause()

        reply = app.query_one(".reply")
        app.screen.selections = {reply: SELECT_ALL}
        before = reply.get_selection(SELECT_ALL)[0]
        for i in range(5):
            app._show_event({"type": "content_delta", "text": f" Changed reply {i}"})
            await pilot.pause()
            assert reply.get_selection(SELECT_ALL)[0] == before
        assert reply._pending_markdown
        await pilot.click("#input")
        await pilot.pause()
        assert not app.screen.selections
        assert reply._pending_markdown is None
        assert "Changed reply" in reply.get_selection(SELECT_ALL)[0]


async def test_dragging_scrollbar_freezes_stream_layout(layout_app):
    app = layout_app
    async with app.run_test(size=(100, 24)) as pilot:
        app.add_user_turn("Synthetic question")
        original = "\n\n".join(f"Paragraph {i}" for i in range(60))
        app.add_assistant_turn(original, "12:00")
        await pilot.pause()
        await pilot.pause()
        chat = app.query_one("#chat")
        reply = app.query_one(".reply")
        bar = chat.vertical_scrollbar
        await pilot.mouse_down(bar, offset=(0, bar.size.height - 2))
        try:
            assert chat.is_vertical_scrollbar_grabbed
            for i in range(5):
                reply.update(original + "\n\nNew output" * (i + 1))
                app._scroll_end()
                await pilot.pause()
                assert reply._markdown == original
        finally:
            await pilot.mouse_up(bar, offset=(0, bar.size.height - 2))
        assert not chat.is_vertical_scrollbar_grabbed


async def test_automatic_follow_ignores_stale_scroll_animation_target(layout_app, monkeypatch):
    app = layout_app
    async with app.run_test(size=(80, 24)):
        chat = app._chat()
        chat.follow_output = True
        original = chat.scroll_end

        def scroll_with_stale_target(**kwargs):
            chat.watch_scroll_y(2, 1)
            original(**kwargs)

        monkeypatch.setattr(chat, "scroll_end", scroll_with_stale_target)
        chat.scroll_to_follow()
        assert chat.follow_output
        chat.watch_scroll_y(2, 1)
        assert not chat.follow_output


async def test_thinking_focus_preserves_transcript_follow(layout_app, monkeypatch):
    from syvrio.clients.tui.thinking import ThinkingPanel, ThinkingText

    app = layout_app
    async with app.run_test(size=(80, 24)) as pilot:
        chat = app._chat()
        panel = ThinkingPanel("Synthetic reasoning", active=True)
        await chat.mount(panel)
        await pilot.pause()
        area = panel.query_one(ThinkingText)
        centered = []
        monkeypatch.setattr(app.screen, "can_view_entire", lambda widget: widget is not area)
        monkeypatch.setattr(
            app.screen, "scroll_to_center", lambda widget, **kwargs: centered.append(widget)
        )
        chat.follow_output = True

        area.focus()
        await pilot.pause()

        assert area.has_focus
        assert chat.follow_output
        assert area not in centered


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
async def test_live_thinking_modes_and_independent_scroll(layout_app, size):
    app = layout_app
    async with app.run_test(size=size) as pilot:
        app.add_user_turn("Synthetic question")
        first = "".join(f"Thought {i}: 合成 detail\n" for i in range(80))
        app._show_event({"type": "reasoning_delta", "text": first})
        panel = app.query_one(ThinkingPanel)
        await wait_for_ui(pilot, lambda: bool(panel.query(ThinkingText)))
        area = panel.query_one(ThinkingText)
        await wait_for_ui(pilot, lambda: area.size.height == 3 and area.is_vertical_scroll_end)
        await pilot.click(panel.query_one(Button))
        assert area.size.height == min(10, size[1] // 3)
        area.focus()
        await pilot.press("pageup")
        await pilot.wait_for_scheduled_animations()
        assert not area.is_vertical_scroll_end
        previous = area.scroll_y
        app._show_event({"type": "reasoning_delta", "text": "Further thought\n" * 40})
        await wait_for_ui(pilot, lambda: area.text.endswith("Further thought\n"))
        assert area.scroll_y == previous
        full = area.text
        app._show_event(
            {"type": "reasoning_end", "text": full, "turn_id": 1, "phase": 0, "seconds": 1.5}
        )
        app._show_event({"type": "reasoning_delta", "text": "Second stage"})
        next_panel = list(app.query(ThinkingPanel))[-1]
        assert next_panel is not panel
        await wait_for_ui(pilot, lambda: bool(next_panel.query(ThinkingText)))
        app._show_event(
            {
                "type": "reasoning_end",
                "text": "Second stage",
                "turn_id": 1,
                "phase": 1,
                "seconds": 2,
            }
        )
        await pilot.pause()
        assert area.display
        assert not next_panel.query_one(ThinkingText).display
        await pilot.click(next_panel.query_one(Button))
        assert next_panel.query_one(ThinkingText).text == "Second stage"


async def test_wheel_pauses_stream_layout_until_bottom(layout_app, monkeypatch):
    from textual.events import MouseScrollUp

    app = layout_app
    async with app.run_test(size=(100, 24)) as pilot:
        app.add_user_turn("Synthetic question")
        original = "\n\n".join(f"Paragraph {i}" for i in range(50))
        app._show_event({"type": "content_delta", "text": original})
        chat = app._chat()
        reply = app.query_one(".reply")
        await wait_for_ui(pilot, lambda: chat.max_scroll_y > 0 and chat.is_vertical_scroll_end)
        field = app.query_one(BarInput)
        monkeypatch.setattr(app._driver, "write", lambda *_: None)
        monkeypatch.setattr(BarInput, "_uses_native_cursor", property(lambda self: True))
        field._show_native_cursor()
        chat.post_message(
            MouseScrollUp(
                chat, x=5, y=5, delta_x=0, delta_y=0, button=0, shift=False, meta=False, ctrl=False
            )
        )
        await pilot.wait_for_scheduled_animations()
        await wait_for_ui(pilot, lambda: not chat.follow_output)
        assert field._cursor_suspended and not field._native_cursor_active
        y, height = chat.scroll_y, reply.virtual_size.height
        for i in range(3):
            app._show_event({"type": "content_delta", "text": f"\n\nNew paragraph {i}"})
            await pilot.pause()
            assert reply._markdown == original
            assert (chat.scroll_y, reply.virtual_size.height) == (y, height)
        chat.scroll_end(animate=False, immediate=True)
        await wait_for_ui(
            pilot,
            lambda: reply._markdown.endswith("New paragraph 2") and chat.is_vertical_scroll_end,
        )
        assert reply.virtual_size.height > height
        assert reply._pending_markdown is None


async def test_conversation_caps_wide_prose_and_wraps_cjk_after_resize(layout_app):
    from rich.cells import cell_len
    from textual.selection import SELECT_ALL

    from syvrio.clients.tui.widgets import ChatReply

    content = "这是一段用于检查中文长句换行的合成回复。" * 10
    app = layout_app
    async with app.run_test(size=(160, 40)) as pilot:
        app.add_user_turn("Synthetic question")
        app.add_assistant_turn(content, "12:00", "Synthetic metadata")
        await pilot.pause()
        reply = app.query_one(ChatReply)
        header = app.query_one(".who-ai")
        meta = app.query_one(".meta")
        assert reply.region.width == app.query_one(".bubble").region.width == 100
        assert reply.region.x == header.region.x == meta.region.x
        assert reply.region.y == header.region.bottom + 1
        assert meta.region.y == reply.region.bottom + 1

        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        chat = app.query_one("#chat")
        assert 0 < reply.region.width < 100
        assert reply.region.right <= chat.scrollable_content_region.right
        rendered = reply.get_selection(SELECT_ALL)[0].splitlines()
        assert all(cell_len(line) <= reply.content_size.width for line in rendered)
        assert "".join(line.strip() for line in rendered) == content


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


async def test_completing_stream_preserves_selected_reply(resident_backend):
    from threading import Event

    from textual.selection import SELECT_ALL

    from syvrio.backend.infra.llm.models import AssistantTurn
    from syvrio.clients.tui.widgets import ChatReply

    owner, client = resident_backend
    release = Event()

    class StreamingModel:
        def chat(self, messages, tools, on_delta=None):
            on_delta("Selectable start")
            assert release.wait(30)
            on_delta(" and")
            return AssistantTurn(content="Selectable start and ending")

    owner._runtime.model = StreamingModel()
    app = ResidentChatApp(client)
    async with app.run_test() as pilot:
        field = app.query_one("#input", Input)
        field.value = "Synthetic question"
        await pilot.press("enter")
        try:
            await wait_for_ui(
                pilot, lambda: any(reply.content_size.width > 20 for reply in app.query(ChatReply))
            )
            reply = app.query_one(ChatReply)
            app.screen.selections = {reply: SELECT_ALL}
            before = reply.get_selection(SELECT_ALL)[0]
            assert before.strip() == "Selectable start"
        finally:
            release.set()
        await asyncio.wait_for(app.workers.wait_for_complete(), 30)
        await pilot.pause()
        assert app.query_one(ChatReply) is reply
        assert reply in app.screen.selections
        assert reply.get_selection(SELECT_ALL)[0] == before
        assert await pilot.click("#input")
        assert reply not in app.screen.selections

        def final_reply_visible():
            return any(
                widget.get_selection(SELECT_ALL)[0].strip() == "Selectable start and ending"
                for widget in app.query(ChatReply)
                if widget.content_size.width
            )

        await wait_for_ui(pilot, final_reply_visible)
        # 释放选区后，下次轮询会用持久化历史重建控件。
        await app._poll(force=True)
        await wait_for_ui(pilot, final_reply_visible)


async def test_resume_unknown_session_falls_back_to_blank_view():
    from syvrio.backend.entries.http.models import HealthResponse
    from syvrio.backend.entries.local.client import ResidentRequestError

    class ResumeClient:
        def request(self, method, path, **kwargs):
            if path.endswith("/switch"):
                raise ResidentRequestError("session not found")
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
            return routes[(method, path)]

    app = ResidentChatApp(ResumeClient(), resume="missing-session")
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.sid is None
        assert app.query_one("#input", Input).has_focus


async def test_ctrl_enter_in_modal_keeps_main_draft(layout_app):
    from syvrio.clients.tui.widgets import PickScreen

    app = layout_app
    submitted: list[str] = []

    async def fake_send(item, version, retry=False):
        submitted.append(item.text)

    async with app.run_test() as pilot:
        app._send = fake_send  # type: ignore[method-assign]
        widget = app.query_one("#input", Input)
        widget.value = "Draft while a picker is open"
        app.push_screen(PickScreen("Choose", [("one", "One")], lambda _: None))
        await pilot.pause()
        assert len(app.screen_stack) == 2
        await pilot.press("ctrl+enter")
        await pilot.pause()
        assert widget.value == "Draft while a picker is open"
        assert submitted == []


async def test_ctrl_c_stops_active_generation_and_keeps_quit_hint_idle(layout_app, monkeypatch):
    app = layout_app
    notices: list[str] = []
    stopped: list[bool] = []
    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notices.append(message))
    monkeypatch.setattr(app, "_stop_generation", lambda: stopped.append(True))
    async with app.run_test():
        app._active_id = 123
        app.action_interrupt()
        assert stopped == [True]
        app._active_id = None
        app.action_interrupt()
        assert stopped == [True]
        assert notices


async def test_discard_delivery_removes_retained_message(layout_app):
    from syvrio.clients.tui.resident import UnsentMessage

    app = layout_app
    async with app.run_test():
        app._unsent.append(UnsentMessage("id", app._submission_view, "retained", ()))
        app.action_discard_delivery()
        assert app._unsent == []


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


async def test_update_screen_recovers_after_restart_interrupt(layout_app, monkeypatch):
    from syvrio.clients.tui.screens import update as update_module
    from syvrio.clients.tui.screens.update import UpdateScreen

    app = layout_app
    original_sleep = asyncio.sleep
    monkeypatch.setattr(update_module.asyncio, "sleep", lambda _: original_sleep(0))
    check_result = {
        "latest": "1.0.0",
        "current": "0.9.0",
        "available": True,
        "managed": True,
        "message": "",
        "state": "running",
        "progress": None,
    }
    watch_results = [
        OSError("connection refused"),
        OSError("connection refused"),
        {"state": "completed", "message": "Update finished.", "progress": None},
    ]
    defaults = {
        ("GET", "/api/health"): {"version": "test", "provider": "local", "model": "test"},
        ("GET", "/api/sessions"): {"items": []},
        ("GET", "/api/chat/queue"): {
            "session_id": None,
            "revision": 0,
            "waiting": [],
            "active": None,
        },
        ("POST", "/api/view/disconnect"): {},
    }

    async def fake_request(method, path, **kwargs):
        if path == "/api/update":
            return check_result
        if path == "/api/update/status":
            event = watch_results.pop(0)
            if isinstance(event, Exception):
                raise event
            return event
        return defaults[(method, path)]

    monkeypatch.setattr(app, "_request", fake_request)
    async with app.run_test() as pilot:
        screen = UpdateScreen()
        app.push_screen(screen)
        await app.workers.wait_for_complete()
        await pilot.pause()
        status = str(screen.query_one("#update-status", Static).content)
        assert "Update finished." in status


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


async def test_update_screen_rediscovers_on_transport_error_and_stops_on_non_transport(
    layout_app, monkeypatch
):
    import httpx

    from syvrio.backend.entries.local import client as local_client_module
    from syvrio.backend.entries.local.client import ResidentClient
    from syvrio.clients.tui.screens import update as update_module
    from syvrio.clients.tui.screens.update import UpdateScreen

    # 1. ResidentClient.rediscover() 从 discover(paths) 刷新 base 和 token。
    fake = ResidentClient.from_endpoint(("http://127.0.0.1:1001", "old-tok"))
    fake.paths = object()
    monkeypatch.setattr(
        local_client_module, "discover", lambda paths: ("http://127.0.0.1:1002", "new-tok")
    )
    assert fake.rediscover() is True
    assert (fake.base, fake.token) == ("http://127.0.0.1:1002", "new-tok")

    # 2. UpdateScreen._watch() 遇传输异常调用 rediscover 重试，遇非传输异常直接报错结束。
    app = layout_app
    original_sleep = asyncio.sleep
    monkeypatch.setattr(update_module.asyncio, "sleep", lambda _: original_sleep(0))
    rediscovered: list[bool] = []
    monkeypatch.setattr(
        app.client, "rediscover", lambda: rediscovered.append(True) or True, raising=False
    )
    check_result = {
        "latest": "1.0.0",
        "current": "0.9.0",
        "available": True,
        "managed": True,
        "message": "",
        "state": "running",
        "progress": None,
    }
    watch_events = [
        httpx.ConnectError("restarting"),
        ValueError("permission denied on status"),
    ]

    async def fake_request(method, path, **kwargs):
        if path == "/api/update":
            return check_result
        if path == "/api/update/status":
            item = watch_events.pop(0)
            raise item
        return {"items": [], "session_id": None, "revision": 0, "waiting": [], "active": None}

    monkeypatch.setattr(app, "_request", fake_request)
    async with app.run_test() as pilot:
        screen = UpdateScreen()
        app.push_screen(screen)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert rediscovered == [True]
        assert "permission denied on status" in str(
            screen.query_one("#update-status", Static).content
        )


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


@pytest.mark.parametrize("fails", [False, True])
async def test_update_screen_ignores_check_completion_after_unmount(layout_app, monkeypatch, fails):
    import httpx

    from syvrio.clients.tui.screens.update import UpdateScreen

    app = layout_app
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_request(method, path, **kwargs):
        if path == "/api/update":
            entered.set()
            await release.wait()
            if fails:
                raise httpx.ConnectError("screen already closed")
            return {
                "latest": "1.0.0",
                "current": "0.9.0",
                "available": True,
                "managed": True,
                "message": "",
                "state": "idle",
                "progress": None,
            }
        return {"items": [], "session_id": None, "revision": 0, "waiting": [], "active": None}

    monkeypatch.setattr(app, "_request", slow_request)
    async with app.run_test() as pilot:
        screen = UpdateScreen()
        app.push_screen(screen)
        await pilot.pause()
        version = screen.query_one("#update-version", Static)
        await entered.wait()
        await app.pop_screen()
        await pilot.pause()
        release.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert not screen.is_attached
        assert str(version.content) == "Checking PyPI…"


async def test_update_screen_filters_future_progress_fields_and_fills_missing(
    layout_app, monkeypatch
):
    from textual.widgets import ProgressBar

    from syvrio.clients.tui.screens.update import UpdateScreen

    app = layout_app

    async def fake_request(method, path, **kwargs):
        if path == "/api/update":
            return {
                "latest": "1.0.0",
                "current": "0.9.0",
                "available": True,
                "managed": True,
                "message": "",
                "state": "completed",
                "progress": None,
            }
        return {"items": [], "session_id": None, "revision": 0, "waiting": [], "active": None}

    monkeypatch.setattr(app, "_request", fake_request)
    async with app.run_test() as pilot:
        screen = UpdateScreen()
        app.push_screen(screen)
        await app.workers.wait_for_complete()
        await pilot.pause()
        screen._show_job(
            {
                "state": "running",
                "message": "Downloading update…",
                "progress": {
                    "stage": "downloading",
                    "message": "Fetching package",
                    "downloaded": 50,
                    "total": 100,
                    "future_field": "ignored",
                },
            }
        )
        status = str(screen.query_one("#update-status", Static).content)
        assert "Fetching package" in status and "50 bytes / 100 bytes" in status
        assert screen.query_one("#update-progress", ProgressBar).progress == 50
        screen._show_job(
            {
                "state": "running",
                "message": "Preparing update…",
                "progress": {"downloaded": 25, "total": 100},
            }
        )
        status = str(screen.query_one("#update-status", Static).content)
        assert "Preparing update…" in status and "25 bytes / 100 bytes" in status
