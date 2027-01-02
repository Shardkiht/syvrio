from __future__ import annotations

import asyncio
import threading

import pytest
from textual.widgets import Button, Input, Static

from syvrio.backend.infra.config import SearchConfig
from syvrio.backend.infra.llm.models import AssistantTurn
from syvrio.backend.infra.persistence import new_message_id
from syvrio.backend.modules.sessions.repo.store import SessionStore
from syvrio.clients.tui.resident import ResidentChatApp

pytestmark = pytest.mark.ui


class FakeChatModel:
    def __init__(self, turns):
        self.turns = list(turns)

    def chat(self, messages, tools, on_delta=None):
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        if on_delta is not None and turn.content:
            half = max(1, len(turn.content) // 2)
            on_delta(turn.content[:half])
            on_delta(turn.content[half:])
        return turn


async def _finish_inference_worker(app, pilot):
    await asyncio.wait_for(app.workers.wait_for_complete(), timeout=30)
    await pilot.pause()


async def _open_resident_inferences(app, pilot):
    from syvrio.clients.tui.screens.inferences import InferenceScreen

    app.query_one("#input", Input).value = "/inferences"
    await pilot.press("enter")
    await _finish_inference_worker(app, pilot)
    assert isinstance(app.screen, InferenceScreen)
    return app.screen


async def _open_resident_pending(app, pilot, line="/pending"):
    from syvrio.clients.tui.screens.pending import PendingScreen

    app.query_one("#input", Input).value = line
    await pilot.press("enter")
    await app.workers.wait_for_complete()
    await pilot.pause()
    assert isinstance(app.screen, PendingScreen)
    return app.screen


async def _wait_until(pilot, predicate, timeout=8):
    async with asyncio.timeout(timeout):
        while not predicate():
            await pilot.pause(0.02)


async def test_inference_edit_failure_preserves_draft_and_retries(
    resident_backend, service, monkeypatch
):
    _, client = resident_backend
    app = ResidentChatApp(client)
    source = service.note("合成事实")
    item = service.propose_inference("原始假设", [source.id], kind="profile")
    request = client.request

    def fail_save(method, path, **kwargs):
        if method == "POST" and path == "/api/commands":
            raise OSError("Synthetic save failure")
        return request(method, path, **kwargs)

    async with app.run_test(size=(100, 30)) as pilot:
        screen = await _open_resident_inferences(app, pilot)
        await pilot.press("e")
        await pilot.pause()
        revised = "修改后的完整草稿\nSecond line with C R E letters."
        editor = screen.query_one("#inference-editor")
        editor.load_text(revised)
        monkeypatch.setattr(client, "request", fail_save)
        await pilot.press("ctrl+s")
        await _finish_inference_worker(app, pilot)
        assert screen._editing and editor.display
        assert editor.text == revised and editor.has_focus
        assert "Synthetic save failure" in str(screen.query_one("#inference-message").render())
        assert service.list_inferences() == [item]

        monkeypatch.setattr(client, "request", request)
        await pilot.press("ctrl+s")
        await _finish_inference_worker(app, pilot)
        assert not screen._editing
        assert screen._current().id != item.id and screen._current().text == revised
        assert screen._filter == "confirmed"


async def test_inference_screen_reject_and_correct_full_text(service, resident_backend):
    from textual.widgets import OptionList

    _, client = resident_backend
    app = ResidentChatApp(client)
    source = service.note("合成事实：先确认边界")
    item = service.propose_inference("可能偏好先确认需求边界", [source.id], kind="profile")
    async with app.run_test(size=(120, 36)) as pilot:
        screen = await _open_resident_inferences(app, pilot)
        await pilot.press("r")
        await _finish_inference_worker(app, pilot)
        assert service.list_inferences()[0].status == "deprecated"

        screen._set_filter("all")
        await pilot.pause()
        listing = screen.query_one("#inference-list", OptionList)
        listing.highlighted = next(
            index for index, option in enumerate(listing.options) if option.id == item.id
        )
        await pilot.pause()
        assert all(button.disabled for button in screen.query("#inference-actions Button"))

        editable = service.propose_inference("可能偏好分阶段交付", [source.id], kind="profile")
        await pilot.press("escape")
        screen = await _open_resident_inferences(app, pilot)
        assert screen._current().id == editable.id
        await pilot.press("e")
        await pilot.pause()
        editor = screen.query_one("#inference-editor")
        assert editor.display and editor.text == editable.text
        revised = (
            editable.text + "；先给最小验证版本，再补充细节。\n第二行保留完整原文，不静默截断。"
        )
        editor.load_text(revised)
        await pilot.press("ctrl+s")
        await _finish_inference_worker(app, pilot)
        records = {record.id: record for record in service.list_inferences()}
        assert records[editable.id].status == "deprecated"
        assert records[editable.id].text == editable.text
        current = screen._current()
        assert current is not None and current.id != editable.id
        assert current.status == "confirmed" and current.source_ids == editable.source_ids
        assert current.text == revised
        assert str(screen.query_one("#inference-detail-text").render()) == revised
        assert not screen._editing


async def test_inference_screen_action_failure_keeps_screen_usable(resident_backend, monkeypatch):
    from syvrio.clients.tui.screens.inferences import InferenceScreen

    owner, client = resident_backend
    app = ResidentChatApp(client)
    source = owner._service.note("合成事实")
    owner._service.propose_inference("可能喜欢安静活动", [source.id], kind="profile")

    def fail(*args, **kwargs):
        raise ValueError("合成推断写入失败")

    monkeypatch.setattr(owner._service, "review_inference", fail)
    async with app.run_test(size=(120, 36)) as pilot:
        screen = await _open_resident_inferences(app, pilot)
        await pilot.press("c")
        await _finish_inference_worker(app, pilot)
        assert isinstance(app.screen, InferenceScreen)
        assert not app._submitting.locked() and not screen._busy
        assert "Command failed" in str(screen.query_one("#inference-message").render())
        assert not screen.query_one("#inference-confirm", Button).disabled
        assert not app.query_one("#input", Input).disabled


async def test_dream_background_continues_after_switching_sessions(
    resident_backend, service, monkeypatch
):
    from syvrio.backend.modules.memory.background import dream

    owner, client = resident_backend
    service.config.chat.default_budget = 1
    service.note("Synthetic source", topic="preferences")
    other = owner._sessions.create()
    started, release = threading.Event(), threading.Event()

    def generate(_, prompt, data, schema):
        started.set()
        assert release.wait(8)
        return schema(summary="Synthetic summary")

    monkeypatch.setattr(dream, "ask", generate)
    app = ResidentChatApp(client)
    async with app.run_test() as pilot:
        try:
            await app._command("/dream run", confirmed=True)
            assert await asyncio.to_thread(started.wait, 15)
            assert not app.query_one("#input", Input).disabled
            await app._select(other.id)
            assert app.sid == other.id
            assert owner._background.dream_status()["state"] == "running"
        finally:
            release.set()
        await _wait_until(pilot, lambda: owner._background.dream_status()["state"] == "paused")
    assert service.profile.read_text().strip() == "Synthetic summary"
    assert not service.list_inferences()


async def test_profile_view_does_not_invoke_model(resident_backend, service, monkeypatch):
    from syvrio.backend.modules.memory.background import dream
    from syvrio.clients.tui.widgets import ProfileScreen

    owner, client = resident_backend
    service.note("Synthetic preference", topic="preferences")
    monkeypatch.setattr(
        dream, "ask", lambda _, prompt, data, schema: schema(summary="Published profile")
    )
    service.config.chat.default_budget = 1
    owner._background.request_dream()
    await asyncio.to_thread(_wait_dream_paused, owner)
    monkeypatch.setattr(dream, "ask", lambda *_: pytest.fail("Viewing a profile called a model"))
    monkeypatch.setattr(
        service, "current_facts", lambda: pytest.fail("Viewing a profile scanned facts")
    )
    app = ResidentChatApp(client)
    async with app.run_test() as pilot:
        await app._command("/profile")
        await pilot.pause()
        assert isinstance(app.screen, ProfileScreen)
        assert str(app.screen.query_one("#profile-text", Static).content) == "Published profile"
        assert "Generated " in str(app.screen.query_one("#profile-meta").render())
        assert "Facts 1" in str(app.screen.query_one("#profile-meta").render())
        await pilot.press("escape")
        assert not isinstance(app.screen, ProfileScreen)
        assert app.query_one("#input", Input).has_focus


def _wait_dream_paused(owner):
    import time

    deadline = time.time() + 8
    while owner._background.dream_status()["state"] != "paused" and time.time() < deadline:
        time.sleep(0.02)


async def test_profile_view_reports_read_failure(resident_backend, service, monkeypatch):
    from syvrio.backend.infra.persistence.database import transaction

    _, client = resident_backend
    with transaction(service.paths) as db:
        db.execute("INSERT INTO profile VALUES(1, 'fixture', 'invalid JSON')")
    app = ResidentChatApp(client)
    notifications = []
    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notifications.append(message))
    async with app.run_test() as pilot:
        await app._command("/profile")
        await pilot.pause()
        assert notifications == ["Could not read the published profile."]
        assert app.query_one("#input", Input).has_focus
        with transaction(service.paths, write=False) as db:
            assert db.execute("SELECT metadata FROM profile").fetchone()[0] == "invalid JSON"


async def test_resident_enter_preserves_unselected_input_and_extra_slashes(
    resident_backend, monkeypatch
):
    from syvrio.clients.tui.widgets import CommandPalette, PickScreen

    _, client = resident_backend
    app = ResidentChatApp(client)
    calls = []
    notices = []
    request = client.request
    notify = app.notify

    def trace_request(method, path, **values):
        if method == "POST" and path == "/api/commands":
            calls.append(values["json"]["line"])
        return request(method, path, **values)

    def trace_notice(message, **kwargs):
        notices.append(message)
        return notify(message, **kwargs)

    monkeypatch.setattr(client, "request", trace_request)
    monkeypatch.setattr(app, "notify", trace_notice)
    async with app.run_test() as pilot:
        widget = app.query_one("#input", Input)
        palette = app.query_one(CommandPalette)
        screen = app.screen
        for line in ("/", "/exi", "/dream r"):
            widget.value = line
            await pilot.pause()
            assert palette.current is None
            await pilot.press("enter")
            assert not calls
            assert notices[-1] == "Complete the command before sending."
            assert widget.value == line and app.screen is screen
        await pilot.press("escape", "enter")
        assert not calls and widget.value == "/dream r"

        for line in ("//rename", "//inferences", "/import extra", "/exit extra"):
            widget.value = line
            await pilot.pause()
            assert palette.current is None
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            assert calls[-1] == line
            assert notices[-1] == "Invalid command."
            assert app.screen is screen

        widget.value = "/dream st"
        await pilot.pause()
        before = len(calls)
        await pilot.press("down", "enter")
        assert len(calls) == before and widget.value == "/dream status"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert calls[-1] == "/dream status"
        assert isinstance(app.screen, PickScreen)
        await pilot.press("escape")

        widget.value = "/sta"
        widget.cursor_position = len(widget.value)
        await pilot.pause()
        before = len(calls)
        await pilot.press("tab")
        assert widget.value == "/status" and len(calls) == before
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert calls[-1] == "/status"


async def test_session_switch_failure_releases_busy(resident_backend, monkeypatch):
    from textual.selection import SELECT_ALL

    owner, client = resident_backend
    original = owner._sessions.create()
    owner._runtime.model = FakeChatModel([AssistantTurn(content="still available")])
    app = ResidentChatApp(client, original.id)
    async with app.run_test() as pilot:
        notices = []
        monkeypatch.setattr(app, "notify", lambda message, **kwargs: notices.append(message))
        app._run_request(app._select("s-20260101-000000-dead"))
        await app.workers.wait_for_complete()
        assert any("Session not found" in message for message in notices)
        assert app.sid == original.id and not app.query_one("#input", Input).disabled
        app.query_one("#input", Input).value = "after failed switch"
        await pilot.press("enter")
        await _wait_until(
            pilot,
            lambda: any(
                "still available" in widget.get_selection(SELECT_ALL)[0]
                for widget in app.query(".reply")
            ),
            timeout=8,
        )
        assert owner._sessions.load(original.id).user_texts() == ["after failed switch"]
        assert "still available" in app.query_one(".reply").get_selection(SELECT_ALL)[0]


def test_auto_start_warms_search_in_background(service, monkeypatch):
    from syvrio.backend.composition.entry import create_api_channel as WebBackend

    started, release = threading.Event(), threading.Event()
    calls = []

    def warm(base_url):
        calls.append(base_url)
        started.set()
        assert release.wait(8)
        return "running"

    service.config.search = SearchConfig(enabled=True, auto_start=True)
    monkeypatch.setattr("syvrio.backend.modules.search.service.daemon.ensure_daemon", warm)
    owner = WebBackend(service=service)
    owner.startup()
    try:
        assert started.wait(5)
        assert not owner.health().busy
        other = owner._sessions.create()
        assert owner.switch_session(other.id).session_id == other.id
        assert calls == [service.config.search.base_url]
    finally:
        release.set()
        owner.shutdown()


def test_search_warmup_thread_unavailable_keeps_backend_usable(service, monkeypatch):
    from syvrio.backend.composition.entry import create_api_channel as WebBackend

    original_start = threading.Thread.start
    errors = []

    def start(thread):
        if thread.name == "syvrio-search-warmup":
            raise RuntimeError("unavailable")
        original_start(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    monkeypatch.setattr(
        "syvrio.backend.composition.assembly.record_event",
        lambda event, exc: errors.append(event),
    )
    owner = WebBackend(service=service)
    owner.startup()
    try:
        assert not owner.health().busy
        assert errors == ["backend.startup_hook_failed"]
    finally:
        owner.shutdown()
    successor = WebBackend(service=service)
    successor.startup()
    successor.shutdown()


async def test_startup_catchup_advances_crashed_session_cursor(service, monkeypatch):
    from syvrio.backend.composition.entry import create_api_channel as WebBackend
    from syvrio.backend.modules.memory.background import distillation

    service.config.search.auto_start = False
    service.initialize_files()
    sessions = SessionStore(service.paths)
    crashed = sessions.create()
    message_id = new_message_id()
    sessions.append(
        crashed, {"type": "message", "id": message_id, "role": "user", "content": "Synthetic fact"}
    )
    calls = []

    def extract(*_):
        calls.append(message_id)
        return distillation.Result(memories=[])

    monkeypatch.setattr(
        "syvrio.backend.infra.llm.catalog.model_metadata",
        lambda _: {"max_input_tokens": 32_000},
    )
    monkeypatch.setattr(distillation, "ask", extract)
    owner = WebBackend(service=service)
    owner.startup()
    try:
        async with asyncio.timeout(8):
            while sessions.load(crashed.id).undistilled_messages():
                await asyncio.sleep(0.02)
        assert not owner.health().busy
        assert not sessions.pending_sessions()
        assert calls == [message_id]
    finally:
        owner.shutdown()


async def test_pending_direct_edit_opens_full_text_and_confirms_unchanged(
    service, resident_backend
):
    from textual.widgets import TextArea

    from syvrio.backend.modules.memory import MemoryDraft
    from syvrio.clients.tui.widgets import PickScreen

    app = ResidentChatApp(resident_backend[1])
    service.create_pending(MemoryDraft(text="Another candidate", topic="review"), "Keep it?", [])
    item = service.create_pending(
        MemoryDraft(text="Original text\nSecond line", topic="review"), "Keep it?", []
    )
    async with app.run_test() as pilot:
        screen = await _open_resident_pending(app, pilot, f"/pending edit {item.id}")
        assert screen.query_one(TextArea).text == item.text
        await pilot.press("ctrl+s")
        assert isinstance(app.screen, PickScreen)
        assert app.screen.query_one("#pick-detail-text", Static).content == item.text
        await pilot.press("escape")
        assert app.screen is screen and service.queue.get(item.id) == item
        await pilot.press("ctrl+s", "down", "enter")
        await app.workers.wait_for_complete()
        assert service.queue.get(item.id) is None
        assert [entry.text for entry in service.current_facts()] == [item.text]


@pytest.mark.parametrize("accepted_first", [False, True])
async def test_resident_redelivery_preserves_next_draft_and_sends_once(
    resident_backend, monkeypatch, accepted_first
):
    import httpx

    _, client = resident_backend
    original = client._submit
    entered, release = threading.Event(), threading.Event()
    attempts = []

    def disconnect(message, sid, files, delivery):
        attempts.append(delivery)
        if len(attempts) == 1:
            if accepted_first:
                original(message, sid, files, delivery)
            entered.set()
            assert release.wait(5)
        if len(attempts) <= 2:
            raise httpx.ReadError("Synthetic connection loss")
        return original(message, sid, files, delivery)

    monkeypatch.setattr(client, "_submit", disconnect)
    app = ResidentChatApp(client)
    async with app.run_test() as pilot:
        widget = app.query_one("#input", Input)
        widget.value = "First message"
        await pilot.press("enter")
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            widget.value = "New unsent draft"
        finally:
            release.set()
        await app.workers.wait_for_complete()
        assert app._unsent and widget.value == "New unsent draft"
        await pilot.press("ctrl+r")
        await app.workers.wait_for_complete()
        rows = client.request("GET", f"/api/sessions/{app.sid}")["items"]
        assert [row["content"] for row in rows if row["role"] == "user"] == ["First message"]
        assert len(attempts) == 3 and len(set(attempts)) == 1
        assert widget.value == "New unsent draft" and not app._unsent


@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_pending_decision_keeps_tui_responsive(
    service, resident_backend, monkeypatch, action
):
    from syvrio.backend.modules.memory import MemoryDraft
    from syvrio.clients.tui.widgets import PickScreen
    from tests.support.storage import rejected

    _, client = resident_backend
    app = ResidentChatApp(client)
    related = service.add(MemoryDraft(text="An existing preference", topic="preferences"))
    item, remaining = [
        service.create_pending(
            MemoryDraft(text=text, topic="preferences"), "Keep this preference?", [related.id]
        )
        for text in ("Synthetic first preference", "Synthetic second preference")
    ]
    started, release = threading.Event(), threading.Event()
    decide = getattr(service, action)

    def delayed_decision(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return decide(*args, **kwargs)

    monkeypatch.setattr(service, action, delayed_decision)
    notifications = []
    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notifications.append(message))
    async with app.run_test(size=(120, 40)) as pilot:
        widget = app.query_one("#input", Input)
        screen = await _open_resident_pending(app, pilot)
        assert screen.query_one("#pending-count", Static).content == "Pending 2"
        assert screen.query_one("#pending-reason", Static).content == (
            f"Keep this preference?\n{related.id}"
        )
        try:
            await pilot.press("r" if action == "reject" else "c")
            await _wait_until(pilot, started.is_set, timeout=5)
            assert screen.query_one("#pending-approve", Button).disabled
            assert app.screen is screen
            if action == "reject":
                await pilot.press("escape")
                widget.value = "/help"
                await pilot.press("enter")
                await _wait_until(pilot, lambda: isinstance(app.screen, PickScreen), timeout=5)
                # 弹窗 push 后需等 compose 完成，标题节点才会挂载。
                await _wait_until(pilot, lambda: bool(app.screen.query(".pick-title")), timeout=5)
                assert app.screen.query_one(".pick-title", Static).content == "Commands"
        finally:
            release.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert [pending.id for pending in service.pending()] == [remaining.id]
        assert {entry.text for entry in service.current_facts()} == (
            {related.text, item.text} if action == "approve" else {related.text}
        )
        if action == "approve":
            assert app.screen is screen
            assert screen.query_one("#pending-text", Static).content == remaining.text
        else:
            assert isinstance(app.screen, PickScreen)
            assert any("reject applied" in message for message in notifications)
            assert item.id in {r.id for r in rejected(service.queue)}
        await pilot.press("escape")
        assert widget.has_focus


async def test_pending_reopen_waits_for_decision_and_preserves_next_draft(
    service, resident_backend, monkeypatch
):
    from textual.widgets import TextArea

    from syvrio.backend.modules.memory import MemoryDraft
    from syvrio.clients.tui.screens.pending import PendingScreen

    _, client = resident_backend
    app = ResidentChatApp(client)
    first, second = [
        service.create_pending(MemoryDraft(text=text, topic="preferences"), "Keep it?", [])
        for text in ("First candidate", "Second candidate")
    ]
    entered, release = threading.Event(), threading.Event()
    reject = service.reject

    def slow_reject(key):
        entered.set()
        assert release.wait(10)
        return reject(key)

    monkeypatch.setattr(service, "reject", slow_reject)
    async with app.run_test() as pilot:
        first_screen = await _open_resident_pending(app, pilot)
        try:
            await pilot.press("r")
            assert await asyncio.to_thread(entered.wait, 5)
            await pilot.press("escape")
            app.query_one("#input", Input).value = "/pending"
            await pilot.press("enter")
            await pilot.pause()
            assert app.screen is app.default_screen
        finally:
            release.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        second_screen = app.screen
        assert isinstance(second_screen, PendingScreen) and second_screen is not first_screen
        assert second_screen.query_one("#pending-text", Static).content == second.text
        assert service.queue.get(first.id) is None
        await pilot.press("e")
        editor = second_screen.query_one(TextArea)
        editor.load_text("Revised second candidate")
        await pilot.press("ctrl+s")
        await app.workers.wait_for_complete()
        assert [row.text for row in service.current_facts()] == ["Revised second candidate"]


async def test_pending_saved_decision_with_truncated_receipt_and_failed_reload(
    service, resident_backend, monkeypatch
):
    from syvrio.backend.entries.commands import dispatcher as commands
    from syvrio.backend.modules.memory import MemoryDraft

    _, client = resident_backend
    app = ResidentChatApp(client)
    full_snapshot = commands._pending_data

    def legacy_receipt(items):
        data = full_snapshot(items)
        return {**data, "rows": data["rows"][:1]}

    monkeypatch.setattr(commands, "_pending_data", legacy_receipt)
    rows = [
        service.create_pending(MemoryDraft(text=text, topic="preferences"), "Keep it?", [])
        for text in ("First candidate", "Second candidate", "Third candidate")
    ]
    notices = []
    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notices.append(message))
    async with app.run_test() as pilot:
        await _open_resident_pending(app, pilot)

        def broken_reload():
            raise OSError("list unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(client, "pending", broken_reload)
            await pilot.press("r")
            await app.workers.wait_for_complete()
            await pilot.pause()
        assert app.screen is app.default_screen
        assert any("reject applied" in msg and "Reopen /pending" in msg for msg in notices)
        assert service.pending() == rows[1:]
        reopened = await _open_resident_pending(app, pilot)
        assert reopened.query_one("#pending-text", Static).content == rows[1].text


@pytest.mark.parametrize("failure", ["write", "transport"])
async def test_pending_interactive_edit_approves_only_final_text(
    service, resident_backend, monkeypatch, failure
):
    from textual.widgets import TextArea

    from syvrio.backend.modules.memory import MemoryDraft

    _, client = resident_backend
    app = ResidentChatApp(client)
    notifications = []
    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notifications.append(message))
    item = service.create_pending(
        MemoryDraft(text="可能喜欢浅烘", topic="preferences"), "Which roast?", []
    )
    async with app.run_test(size=(120, 40)) as pilot:
        widget = app.query_one("#input", Input)
        screen = await _open_resident_pending(app, pilot)
        await pilot.press("e")
        field = screen.query_one(TextArea)
        assert field.text == item.text and field.has_focus
        edited = "喜欢中烘咖啡\n冲煮时使用滤纸。"
        field.load_text(edited)
        await pilot.press("enter")
        assert field.text == "\n" + edited
        assert service.pending() == [item]

        def fail_approval(*args, **kwargs):
            raise OSError("synthetic write failure")

        with monkeypatch.context() as patch:
            if failure == "write":
                patch.setattr(service, "approve", fail_approval)
            else:
                request = client.request

                def broken_transport(method, path, **kwargs):
                    if path == "/api/commands":
                        raise OSError("synthetic connection error")
                    return request(method, path, **kwargs)

                patch.setattr(client, "request", broken_transport)
            await pilot.press("ctrl+s")
            await app.workers.wait_for_complete()
            await pilot.pause()
        assert app.screen is screen and field.text == "\n" + edited and field.has_focus
        assert service.pending() == [item]
        await pilot.press("ctrl+s")
        await app.workers.wait_for_complete()
        await pilot.pause()
        entries = service.store.entries(include_inactive=True)
        assert [(entry.text, entry.status, entry.supersedes) for entry in entries] == [
            (edited, "active", None)
        ]
        assert service.pending() == [] and app.sid is None and widget.value == ""
        assert not app.query(".bubble") and not app.query(".reply")
        assert app.screen is app.default_screen and widget.has_focus
        assert any("edit applied" in message for message in notifications)


async def test_reading_diagnostics_records_state_transitions_without_content(
    layout_app, monkeypatch
):
    from syvrio.clients.tui import widgets as chat_widgets

    logged = []
    monkeypatch.setattr(
        chat_widgets, "record_event", lambda *args, **kwargs: logged.append((args, kwargs))
    )
    app = layout_app
    async with app.run_test() as pilot:
        await pilot.pause()
        chat = app._chat()
        logged.clear()
        chat.follow_output = False
        chat.record_reading_state()
        chat.record_reading_state()
        chat.selecting = True
        chat.record_reading_state()
        assert len(logged) == 2
        assert all(args == ("reading.changed",) for args, _ in logged)
        assert logged[0][1]["follow"] is False and logged[1][1]["selecting"] is True
        assert all(
            type(value) in (bool, int, float) for _, state in logged for value in state.values()
        )


async def test_switch_defers_distill_then_catches_up_in_background(resident_backend, monkeypatch):
    from syvrio.backend.modules.memory import MemoryDraft
    from syvrio.backend.modules.memory.background import distillation

    owner, client = resident_backend
    entered, release = threading.Event(), threading.Event()

    def extract(service, prompt, data, schema):
        entered.set()
        assert release.wait(8)
        return schema(memories=[MemoryDraft(text=data["source_text"], topic="preferences")])

    monkeypatch.setattr(
        "syvrio.backend.infra.llm.catalog.model_metadata",
        lambda _: {"max_input_tokens": 32_000},
    )
    monkeypatch.setattr(distillation, "ask", extract)
    first = owner._sessions.create()
    second = owner._sessions.create()
    owner._sessions.append(
        first, {"type": "message", "role": "user", "id": "u1", "content": "Synthetic preference"}
    )
    client.request("POST", f"/api/sessions/{first.id}/switch")
    try:
        client.request("POST", f"/api/sessions/{second.id}/switch")
        assert await asyncio.to_thread(entered.wait, 5)
        assert client.request("GET", "/api/chat/queue")["session_id"] == second.id
        assert not owner._service.current_facts()
    finally:
        release.set()
    for _ in range(100):
        if not owner._sessions.load_snapshot(first.id).undistilled_messages():
            break
        await asyncio.sleep(0.05)
    assert not owner._sessions.load_snapshot(first.id).undistilled_messages()
    assert [fact.text for fact in owner._service.current_facts()] == ["Synthetic preference"]


async def test_startup_catchup_does_not_block_switching(service, monkeypatch):
    from syvrio.backend.composition.entry import create_api_channel as WebBackend
    from syvrio.backend.modules.memory.background import distillation

    service.config.search.auto_start = False
    service.initialize_files()
    sessions = SessionStore(service.paths)
    crashed = sessions.create()
    sessions.append(
        crashed,
        {"type": "message", "id": new_message_id(), "role": "user", "content": "Synthetic message"},
    )
    started, release = threading.Event(), threading.Event()

    def slow_extract(*_):
        started.set()
        assert release.wait(8)
        return distillation.Result(memories=[])

    monkeypatch.setattr(
        "syvrio.backend.infra.llm.catalog.model_metadata",
        lambda _: {"max_input_tokens": 32_000},
    )
    monkeypatch.setattr(distillation, "ask", slow_extract)
    owner = WebBackend(service=service)
    owner.startup()
    try:
        assert await asyncio.to_thread(started.wait, 5)
        assert not owner.health().busy
        other = sessions.create()
        assert owner.switch_session(other.id).session_id == other.id
        release.set()
        for _ in range(100):
            if not sessions.load(crashed.id).undistilled_messages():
                break
            await asyncio.sleep(0.02)
        assert owner._runtime.current.id == other.id
    finally:
        release.set()
        owner.shutdown()


async def test_terminal_confirms_dream_through_the_shared_command(resident_backend, monkeypatch):
    from syvrio.backend.modules.chat.models import CommandResult
    from syvrio.clients.tui.widgets import PickScreen

    owner, client = resident_backend
    app = ResidentChatApp(client)
    calls = []
    cards = []

    def dream(argument):
        calls.append(argument)
        return CommandResult("ok", "dream", "dream", "Shared Dream receipt.", {"rows": []})

    monkeypatch.setattr(owner._app_service.reflection, "command", dream)
    monkeypatch.setattr(app, "add_card", lambda text, *args: cards.append(text))
    async with app.run_test() as pilot:
        await app._command("/dream")
        await pilot.pause()
        assert isinstance(app.screen, PickScreen)
        await pilot.press("escape")
        assert not calls

        await app._command("/dream run")
        await pilot.pause()
        await pilot.press("down", "enter")
        await pilot.pause()
        await app.workers.wait_for_complete()
        assert calls == ["run"] and cards[-1] == "Shared Dream receipt."

        await app._command("/dream status")
        await pilot.pause()
        assert calls == ["run", "status"]


class GatedChatModel:
    """每个回合在返回前等待各自的 Event，用于精确构造"请求进行中"的窗口。"""

    def __init__(self, turns, stream_first=False):
        self.turns = list(turns)
        self.gates: list[threading.Event] = []
        self._gate_index = 0
        self.calls: list[str] = []
        self.stream_first = stream_first

    def chat(self, messages, tools, on_delta=None):
        self.calls.append(str(messages[-1]["content"]) if messages else "")
        gate = (
            self.gates[self._gate_index]
            if self._gate_index < len(self.gates)
            else threading.Event()
        )
        self._gate_index += 1
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        if self.stream_first and on_delta is not None and turn.content:
            half = max(1, len(turn.content) // 2)
            on_delta(turn.content[:half])
            on_delta(turn.content[half:])
        gate.wait(timeout=30)
        if not self.stream_first and on_delta is not None and turn.content:
            half = max(1, len(turn.content) // 2)
            on_delta(turn.content[:half])
            on_delta(turn.content[half:])
        return turn


async def test_resident_ctrl_enter_routes_slash_commands_during_a_turn(
    resident_backend, monkeypatch
):
    owner, client = resident_backend
    model = GatedChatModel([AssistantTurn(content="Synthetic reply")])
    gate = threading.Event()
    model.gates.append(gate)
    owner._runtime.model = model
    session = owner._sessions.create()
    app = ResidentChatApp(client, session.id)
    notices = []
    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notices.append(message))
    async with app.run_test() as pilot:
        widget = app.query_one("#input", Input)
        try:
            widget.value = "Synthetic turn"
            await pilot.press("enter")
            await _wait_until(pilot, lambda: bool(app._active_id and model.calls), 5)
            widget.value = "/undo extra"
            await pilot.press("ctrl+enter")
            await _wait_until(pilot, lambda: "Invalid command." in notices, 3)
            # 无效命令的原文保留在输入框，便于修改后重发。
            assert widget.value == "/undo extra"
            assert app._active_id and [item.splitlines()[-1] for item in model.calls] == [
                "Synthetic turn"
            ]
            widget.value = "/status"
            await pilot.press("ctrl+enter")
            await _wait_until(
                pilot,
                lambda: any("Generating: yes" in str(card.content) for card in app.query(".card")),
                3,
            )
            assert owner._sessions.load(session.id).user_texts() == ["Synthetic turn"]
        finally:
            gate.set()


async def test_attachment_picker_send_and_undo_through_resident(resident_backend, tmp_path):
    from textual.widgets import TextArea

    from syvrio.clients.tui.screens.attachments import AttachmentScreen

    owner, client = resident_backend
    owner._runtime.model = FakeChatModel([AssistantTurn(content="Both files received")])
    paths = [tmp_path / name for name in ("first.txt", "second.md")]
    for path in paths:
        path.write_text(path.name, encoding="utf-8")
    app = ResidentChatApp(client)
    async with app.run_test(size=(120, 40)) as pilot:
        await app._command("/import")
        await pilot.pause()
        assert isinstance(app.screen, AttachmentScreen)
        app.screen.query_one(TextArea).load_text(str(paths[0]))
        await pilot.click("#attach-selected")
        await pilot.pause()
        await app._command("/import")
        await pilot.pause()
        duplicate = tmp_path / "renamed.md"
        duplicate.write_bytes(paths[0].read_bytes())
        app.screen.query_one(TextArea).load_text("\n".join(map(str, (duplicate, paths[1]))))
        await pilot.click("#attach-selected")
        await pilot.pause()
        assert app._uploads[app.sid] == tuple(paths)
        composer = app.query_one("#input", Input)
        composer.value = "Read both attachments"
        await pilot.press("enter")
        await _wait_until(
            pilot, lambda: bool(app.sid and app.query(".reply") and not app._ask_active), 15
        )
        assert owner._sessions.verify_attachments() == (2, [])
        message = owner._sessions.load(app.sid).user_texts()[-1]
        assert message == "Read both attachments"
        await pilot.click("#undo-turn")
        from syvrio.clients.tui.widgets import PickScreen

        await _wait_until(pilot, lambda: isinstance(app.screen, PickScreen), 8)
        await pilot.press("down", "enter")
        await _wait_until(pilot, lambda: composer.value == message, 10)
        assert composer.has_focus
        assert owner._sessions.load(app.sid).user_texts() == []
        assert all(path.is_file() for path in paths)


async def test_archive_confirmation_defaults_to_cancel_and_targets_selected_row(resident_backend):
    from syvrio.clients.tui.widgets import PickScreen, SessionPickerScreen

    owner, client = resident_backend
    store = owner._sessions
    current, target = store.create(), store.create()
    for item, title in ((current, "Current chat"), (target, "Archive me")):
        store.rename(item, title)
        store.append(
            item, {"type": "message", "role": "user", "id": new_message_id(), "content": title}
        )
    app = ResidentChatApp(client, current.id)
    async with app.run_test(size=(120, 40)) as pilot:
        await app._poll(force=True)
        await app._command("/sessions")
        await pilot.pause()
        picker = app.screen
        assert isinstance(picker, SessionPickerScreen)
        picker.query_one("#picker-input", Input).value = "Archive me"
        await pilot.pause()
        await pilot.press("ctrl+d")
        await pilot.pause()
        assert isinstance(app.screen, PickScreen)
        assert "Archive me" in app.screen._title
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen is picker and store.exists(target.id)
        await pilot.click("#session-delete")
        await pilot.pause()
        await pilot.press("down", "enter")
        await _wait_until(pilot, lambda: store.exists(target.id, archived=True), 10)
        assert store.exists(current.id) and app.sid == current.id


async def test_provider_key_entry_and_removal_confirmation_use_resident_commands(
    resident_backend, monkeypatch
):
    from textual.widgets import ListView

    from syvrio.clients.tui.widgets import TextInputScreen

    _, client = resident_backend
    app = ResidentChatApp(client)
    sent = []
    original = client.request
    provider = {
        "key": "spark",
        "label": "Spark",
        "current": False,
        "configured": False,
        "can_remove_key": False,
        "endpoint": "",
    }
    shared = dict(provider, key="shared", label="Shared", configured=True)

    def request(method, path, **kwargs):
        if method == "GET" and path == "/api/settings/providers":
            return {"items": [provider.copy(), shared.copy()]}
        if method == "POST" and path == "/api/settings/providers/spark":
            sent.append((path, kwargs["json"]))
            has_key = kwargs["json"]["action"] != "remove_key"
            provider.update(configured=has_key, can_remove_key=has_key)
            return {"message": "Updated"}
        return original(method, path, **kwargs)

    async def choose(index):
        listing = app.screen.query_one("#pick-list", ListView)
        listing.index = index
        listing.focus()
        await pilot.press("enter")
        await pilot.pause()

    monkeypatch.setattr(client, "request", request)
    async with app.run_test(size=(120, 40)) as pilot:
        await app._providers()
        await pilot.pause()
        await choose(1)
        choices = app.screen.query_one("#pick-list", ListView).children
        assert [item.value for item in choices] == ["update_key", "set_endpoint"]
        await pilot.press("escape")
        await pilot.pause()

        await app._providers()
        await pilot.pause()
        await choose(0)
        choices = app.screen.query_one("#pick-list", ListView).children
        assert [item.value for item in choices] == ["set_key", "set_endpoint"]
        await choose(0)
        assert isinstance(app.screen, TextInputScreen)
        editor = app.screen.query_one("#pick-input", Input)
        assert editor.password
        editor.value = "test-key"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert sent == [
            (
                f"/api/settings/providers/{provider['key']}",
                {"action": "set_key", "confirmed": False, "api_key": "test-key"},
            )
        ]
        for confirm in (False, True):
            await app._providers()
            await pilot.pause()
            await choose(0)
            choices = app.screen.query_one("#pick-list", ListView).children
            assert [item.value for item in choices] == ["update_key", "set_endpoint", "remove_key"]
            await choose(2)
            assert app.screen.query_one("#pick-list", ListView).highlighted_child.value is False
            await choose(int(confirm))
            await app.workers.wait_for_complete()
            assert len(sent) == 1 + int(confirm)
        assert sent[-1][1] == {"action": "remove_key", "confirmed": True}
        await app._providers()
        await pilot.pause()
        await choose(0)
        choices = app.screen.query_one("#pick-list", ListView).children
        assert [item.value for item in choices] == ["set_key", "set_endpoint"]
