"""Application Conversation 用例：不启动 Textual。"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from syvrio.backend.composition.service import ApplicationService
from syvrio.backend.infra.config import ChatConfig, Config, LLMConfig, RetrievalConfig
from syvrio.backend.infra.llm.models import AssistantTurn
from syvrio.backend.infra.persistence.errors import (
    ConversationError,
    SessionProtectedError,
)
from syvrio.backend.modules.chat.conversation import ConversationUseCases
from syvrio.backend.modules.chat.directory import ConversationDirectory
from syvrio.backend.modules.chat.models import TurnCallbacks
from syvrio.backend.modules.chat.service.context import ContextManager
from syvrio.backend.modules.chat.service.runtime import AgentRuntime
from syvrio.backend.modules.chat.turns import ConversationTurn, TurnRegistry
from syvrio.backend.modules.memory import MemoryService
from syvrio.backend.modules.sessions.repo.store import SessionStore

pytestmark = pytest.mark.agent


class FakeModel:
    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0

    def chat(self, messages, tools, on_delta=None):
        self.calls += 1
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        if on_delta is not None and turn.content:
            half = max(1, len(turn.content) // 2)
            on_delta(turn.content[:half])
            on_delta(turn.content[half:])
        return turn


class GatedModel(FakeModel):
    def __init__(self, turns):
        super().__init__(turns)
        self.entered = threading.Event()
        self.release = threading.Event()

    def chat(self, messages, tools, on_delta=None):
        self.entered.set()
        self.release.wait(5)
        return super().chat(messages, tools, on_delta)


class FakeSummarizer:
    def summarize(self, previous, transcript, max_chars=1200):
        return "summary"


def build(tmp_path, turns):
    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(),
        chat=ChatConfig(context_window=32000, auto_recall=0, recall_rewrite=False),
        retrieval=RetrievalConfig(method="keyword"),
    )
    service = MemoryService(config)
    service.initialize_files()
    runtime = AgentRuntime(
        service,
        FakeModel(turns),
        SessionStore(config.vault),
        summarizer=FakeSummarizer(),
        config=config.chat,
    )
    runtime.start()
    return runtime, ConversationUseCases(runtime, runtime.sessions)


def test_turn_streams_in_order_and_binds_session(tmp_path):
    runtime, conv = build(tmp_path, [AssistantTurn(content="abcdef")])
    session = runtime.ensure_session()
    deltas: list[str] = []
    events: list[str] = []
    token = conv.begin_turn(None)
    result = conv.run_turn(
        "hello",
        TurnCallbacks(on_delta=deltas.append, on_event=events.append),
        token,
    )

    assert result.status == "ok"
    assert result.content == "abcdef"
    assert result.session_id == session.id
    assert deltas == ["abc", "def"]
    assert conv.ask_active is True  # UI 终态确认前仍占用请求槽
    assert conv.end_turn(result.turn_id) is True
    assert conv.ask_active is False
    assert runtime.sessions.load(session.id).user_texts() == ["hello"]


@pytest.mark.parametrize("fail_queued_start", [False, True])
def test_application_owns_admitted_turns_across_views(tmp_path, monkeypatch, fail_queued_start):
    runtime, _ = build(tmp_path, [])
    runtime.model = GatedModel([AssistantTurn(content="answer") for _ in range(3)])
    owner = ApplicationService(runtime, runtime.service)
    scheduling = owner.conversation.scheduling

    def new_channel():
        sibling = AgentRuntime(runtime.service, runtime.model, runtime.sessions)
        sibling.start()
        return ApplicationService(
            sibling,
            runtime.service,
            registry=scheduling.registry,
            settings_lock=scheduling.settings_lock,
        )

    directory = ConversationDirectory(owner, new_channel)
    channel, first = directory.submit("alice", "first", None)
    sid = first.session_id
    try:
        assert runtime.model.entered.wait(5)
        assert directory.select("bob", sid) is channel
        assert directory.channel("bob") is channel is owner
        assert channel.conversation.current_id == sid
        _, second = directory.submit("bob", "second", sid)
        _, third = directory.submit("alice", "third", sid)
        assert owner.conversation.active_turn is first
        assert scheduling.registry.get(second.turn_id, sid) is second
        assert [row["turn_id"] for row in scheduling.queue_state()["waiting"]] == [
            second.turn_id,
            third.turn_id,
        ]
        assert [item.line for item in owner.conversation.queue_snapshot().items] == [
            "second",
            "third",
        ]
        assert not scheduling.cancel(second.turn_id)
        directory.disconnect("alice")
        assert directory.queue_state("bob")["active"]["turn_id"] == first.turn_id
        if fail_queued_start:
            start = threading.Thread.start

            def fail_second(thread):
                if thread.name == f"syvrio-turn-{second.turn_id}":
                    raise RuntimeError("synthetic startup failure")
                start(thread)

            monkeypatch.setattr(threading.Thread, "start", fail_second)
    finally:
        runtime.model.release.set()
    assert third.finished.wait(5)
    assert scheduling.activity() == (False, None)
    assert owner.conversation.queue_snapshot().count == 0

    async def replay(turn):
        return [event async for event in turn.events() if event is not None]

    events = asyncio.run(replay(second))
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    assert events[-1].type == ("failed" if fail_queued_start else "done")
    third_events = asyncio.run(replay(third))
    assert third_events[-1].type == ("failed" if fail_queued_start else "done")
    expected = ["first"] if fail_queued_start else ["first", "second", "third"]
    assert runtime.sessions.load(sid).user_texts() == expected


@pytest.mark.parametrize("queued", [False, True])
def test_submission_id_is_visible_before_admission_returns(tmp_path, monkeypatch, queued):
    runtime, conv = build(tmp_path, [])
    runtime.model = GatedModel([AssistantTurn(content="answer") for _ in range(2)])
    scheduler = conv.scheduling
    sid = runtime.ensure_session().id
    if queued:
        scheduler.submit("first", sid)
    submit = scheduler.submit
    observed = []

    def observe(*args, **kwargs):
        turn = submit(*args, **kwargs)
        state = scheduler.queue_state()
        observed.append(state["waiting"][0] if queued else state["active"])
        return turn

    monkeypatch.setattr(scheduler, "submit", observe)
    key = "ab" * 16
    try:
        receipt = scheduler.submit_once(key, "next", sid)
        assert observed[0]["turn_id"] == receipt["turn_id"]
        assert observed[0].get("submission_id") == key
    finally:
        runtime.model.release.set()
        scheduler.shutdown()


def test_evicted_unsaved_submission_is_not_reported_in_history(tmp_path, monkeypatch):
    runtime, conv = build(tmp_path, [])
    runtime.model = GatedModel([AssistantTurn(content="answer") for _ in range(12)])
    scheduler = conv.scheduling
    sid = runtime.ensure_session().id
    saved_key, failed_key = "ab" * 16, "cd" * 16
    first = scheduler.submit_once(saved_key, "first", sid)
    try:
        assert runtime.model.entered.wait(5)
        second = scheduler.submit_once(failed_key, "queued", sid)
        queued = scheduler.registry.get(second["turn_id"], sid)
        assert queued is not None
        assert scheduler.submit_once(failed_key, "queued", sid) == second
        assert len(scheduler.queue_state()["waiting"]) == 1
        start = threading.Thread.start

        def fail_queued(thread):
            if thread.name == f"syvrio-turn-{queued.turn_id}":
                raise RuntimeError("synthetic worker startup failure")
            start(thread)

        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", fail_queued)
            runtime.model.release.set()
            assert queued.finished.wait(5)
        assert queued.message_id is None
        with pytest.raises(ConversationError) as failed:
            scheduler.submit_once(failed_key, "queued", sid)
        assert failed.value.code == "delivery_unknown"
        for index in range(10):
            assert scheduler.submit(f"later {index}", sid).finished.wait(5)
        assert scheduler.registry.get(first["turn_id"], sid) is None
        assert scheduler.registry.get(second["turn_id"], sid) is None
        assert scheduler.submit_once(saved_key, "first", sid)["history_only"]
        with pytest.raises(ConversationError) as unknown:
            scheduler.submit_once(failed_key, "queued", sid)
        assert unknown.value.code == "delivery_unknown"
        assert runtime.sessions.load(sid).user_texts() == [
            "first",
            *(f"later {i}" for i in range(10)),
        ]
    finally:
        runtime.model.release.set()
        scheduler.shutdown()


def test_redelivery_after_restart_uses_only_confirmed_history(tmp_path):
    runtime, conv = build(tmp_path, [AssistantTurn(content="answer")])
    sid = runtime.ensure_session().id
    scheduler = conv.scheduling
    saved_key, reserved_key = "bc" * 16, "de" * 16
    receipt = scheduler.submit_once(saved_key, "first", sid)
    turn = scheduler.registry.get(receipt["turn_id"], sid)
    assert turn is not None and turn.finished.wait(5)
    assert turn.message_id is not None
    scheduler.shutdown()

    restarted = TurnRegistry()
    receipts = runtime.sessions.receipts

    def should_not_submit():
        pytest.fail("a retry must not start another turn")

    saved = receipts.reserve(saved_key, "", "unused")
    assert saved is not None
    assert receipts.reserve(reserved_key, saved.request_digest, saved.instance) is None
    assert restarted.submit_once(receipts, saved_key, "first", sid, None, should_not_submit) == {
        "session_id": sid,
        "submission_id": saved_key,
        "turn_id": receipt["turn_id"],
        "text": "first",
        "history_only": True,
    }
    with pytest.raises(ConversationError) as unknown:
        restarted.submit_once(receipts, reserved_key, "first", sid, None, should_not_submit)
    assert unknown.value.code == "delivery_unknown"
    assert runtime.sessions.load(sid).user_texts() == ["first"]


def test_delivery_receipt_survives_restart_before_the_reply_finishes(tmp_path):
    runtime, conv = build(tmp_path, [])
    runtime.model = GatedModel([AssistantTurn(content="answer")])
    scheduler = conv.scheduling
    sid = runtime.ensure_session().id
    key = "e1" * 16
    accepted = scheduler.submit_once(key, "Hello", sid)
    turn = scheduler.registry.get(accepted["turn_id"], sid)

    def should_not_submit():
        pytest.fail("Recovery must not resubmit a saved user message.")

    try:
        assert turn is not None and turn.saved_or_closed.wait(5)
        assert runtime.model.entered.wait(5) and not turn.finished.is_set()
        assert turn.message_id is not None
        assert runtime.sessions.load(sid).user_texts() == ["Hello"]
        recovered = TurnRegistry().submit_once(
            runtime.sessions.receipts, key, "Hello", sid, None, should_not_submit
        )
        assert recovered == {
            "session_id": sid,
            "submission_id": key,
            "turn_id": accepted["turn_id"],
            "text": "Hello",
            "history_only": True,
        }
    finally:
        runtime.model.release.set()
        scheduler.shutdown()


def test_failed_receipt_write_rolls_back_message_and_does_not_report_delivery(
    tmp_path, monkeypatch
):
    runtime, conv = build(tmp_path, [])
    scheduler = conv.scheduling
    session = runtime.ensure_session()
    key = "ef" * 16

    def fail_receipt_write(*args):
        raise OSError("synthetic receipt write failure")

    monkeypatch.setattr(runtime.sessions.receipts, "complete", fail_receipt_write)
    try:
        receipt = scheduler.submit_once(key, "Hello", session.id)
        turn = scheduler.registry.get(receipt["turn_id"], session.id)
        assert turn is not None and turn.finished.wait(5)
        assert turn.message_id is None
        assert runtime.model.calls == 0
        assert session.user_texts() == []
        assert runtime.sessions.load(session.id).user_texts() == []
        held = runtime.sessions.receipts.reserve(key, "", "read-only")
        assert held is not None and held.session_id is None and held.turn_id is None
        with pytest.raises(ConversationError) as unknown:
            scheduler.submit_once(key, "Hello", session.id)
        assert unknown.value.code == "delivery_unknown"
    finally:
        scheduler.shutdown()


def test_turn_settings_are_fixed_before_the_worker_starts(tmp_path, monkeypatch):
    runtime, conv = build(tmp_path, [AssistantTurn(content="original model")])
    budgets = []
    prepare = ContextManager.prepare

    def record_budget(manager, *args, **kwargs):
        budgets.append(manager.config.context_window)
        return prepare(manager, *args, **kwargs)

    monkeypatch.setattr(ContextManager, "prepare", record_budget)
    first = conv.begin_turn()
    runtime.model = FakeModel([AssistantTurn(content="new model")])
    runtime.config.context_window = 16000
    original = conv.run_turn("first", TurnCallbacks(), first)
    assert original.content == "original model"
    assert conv.end_turn(original.turn_id)

    second = conv.begin_turn()
    updated = conv.run_turn("second", TurnCallbacks(), second)
    assert updated.content == "new model"
    assert conv.end_turn(updated.turn_id)
    assert budgets == [32000, 16000]


def test_fifo_queue_keeps_submit_order_and_session(tmp_path):
    runtime, conv = build(tmp_path, [])
    first = runtime.ensure_session()
    second = runtime.sessions.create()
    runtime.resume(second.id, close_current=False)
    conv.begin_turn(second.id)
    a = conv.submit_during_ask("first")
    b = conv.submit_during_ask("second")
    safe = conv.submit_during_ask("/status")
    undo = conv.submit_during_ask("/undo")

    assert a.kind == b.kind == "queued"
    assert [item.line for item in conv.queue_snapshot().items] == ["first", "second"]
    assert {item.session_id for item in conv.queue_snapshot().items} == {second.id}
    assert safe.kind == "command"
    assert undo.kind == "undo"
    assert conv.undo_requested is True
    assert [item.line for item in conv.queue_snapshot().items] == ["first", "second"]
    assert conv.cancel_event is not None and conv.cancel_event.is_set()
    assert first.id != second.id


def test_generation_stays_bound_to_original_session_after_switch(tmp_path):
    runtime, conv = build(tmp_path, [])
    model = GatedModel([AssistantTurn(content="reply for A")])
    runtime.model = model
    a = runtime.ensure_session()
    runtime.sessions.append(a, {"type": "message", "id": "a0", "role": "user", "content": "old"})
    b = runtime.sessions.create()
    token = conv.begin_turn(a.id)

    outcome = {}
    thread = threading.Thread(
        target=lambda: outcome.setdefault(
            "result",
            conv.run_turn("question A", TurnCallbacks(), token, a.id),
        ),
        daemon=True,
    )
    thread.start()
    assert model.entered.wait(5)
    conv.switch(b.id)
    model.release.set()
    thread.join(10)

    assert outcome["result"].status == "ok"
    assert conv.current_id == b.id
    loaded_a = runtime.sessions.load(a.id)
    assert "question A" in loaded_a.user_texts()
    assert loaded_a.title() != ""
    assert [
        record["content"] for record in loaded_a.records if record.get("type") == "assistant"
    ] == ["reply for A"]
    assert runtime.sessions.load(b.id).user_texts() == []


def test_undo_targets_only_bound_user_message(tmp_path):
    runtime, conv = build(tmp_path, [])
    session = runtime.ensure_session()
    runtime.sessions.append(
        session, {"type": "message", "id": "u0", "role": "user", "content": "earlier"}
    )
    runtime.sessions.append(
        session, {"type": "message", "id": "u1", "role": "user", "content": "current"}
    )
    conv.begin_turn(session.id)
    conv.bind_user_message("u1")

    outcome = conv.perform_undo(session.id, "u1")

    assert outcome.restored == "current"
    assert runtime.sessions.load(session.id).user_texts() == ["earlier"]
    assert not conv.undo_requested


def test_undo_without_bound_message_keeps_earlier_turn(tmp_path):
    runtime, conv = build(tmp_path, [])
    session = runtime.ensure_session()
    runtime.sessions.append(
        session, {"type": "message", "id": "u0", "role": "user", "content": "earlier"}
    )
    conv.begin_turn(session.id)

    outcome = conv.perform_undo(session.id, None)

    assert outcome.restored is None
    assert runtime.sessions.load(session.id).user_texts() == ["earlier"]


def test_removing_paused_turns_resumes_only_when_the_last_one_leaves(tmp_path):
    runtime, conv = build(tmp_path, [])
    sid = runtime.ensure_session().id
    first, second = (ConversationTurn(sid, text) for text in ("first", "second"))
    for turn in (first, second):
        conv.enqueue_turn(turn)
    conv.pause_after_undo(True)

    conv.scheduling.remove_queued(first.turn_id)
    assert first.finished.is_set()
    assert conv.queue_snapshot().paused
    assert [item.line for item in conv.queue_snapshot().items] == ["second"]
    conv.scheduling.remove_queued(second.turn_id)
    assert second.finished.is_set()
    assert not conv.queue_snapshot().paused
    assert not conv.has_queued


def test_queue_pauses_after_successful_undo(tmp_path):
    runtime, conv = build(tmp_path, [])
    session = runtime.ensure_session()
    runtime.sessions.append(
        session, {"type": "message", "id": "u1", "role": "user", "content": "current"}
    )
    conv.begin_turn(session.id)
    conv.enqueue(session.id, "queued")
    conv.bind_user_message("u1")

    outcome = conv.perform_undo(session.id, "u1")

    assert outcome.restored == "current"
    assert outcome.paused is True
    assert conv.queue_paused_after_undo is True
    conv.resume_after_undo()
    assert conv.queue_paused_after_undo is False


def test_delete_guard_protects_current_and_queued_sessions(tmp_path):
    runtime, conv = build(tmp_path, [])
    current = runtime.ensure_session()
    other = runtime.sessions.create()

    allowed, reason = conv.delete_guard(current.id)
    assert not allowed and "Archive" in reason
    assert conv.archive_guard(current.id) == (True, None)
    allowed, reason = conv.delete_guard(other.id)
    assert allowed

    conv.enqueue(other.id, "queued")
    allowed, reason = conv.delete_guard(other.id)
    assert not allowed and "queued" in reason


@pytest.mark.parametrize("status", ["active", "deprecated"])
def test_refuses_session_delete_if_memory_was_written_during_confirmation(tmp_path, status):
    runtime, conv = build(tmp_path, [])
    target = runtime.sessions.create()
    runtime.sessions.append(
        target,
        {"type": "message", "id": "m-source", "role": "user", "content": "The original source"},
    )
    assert conv.delete_guard(target.id) == (True, None)
    conv.archive_session(target.id)
    from syvrio.backend.infra.persistence.database import transaction

    original = runtime.sessions.load(target.id, archived=True).records
    with transaction(runtime.service.paths):
        fact = runtime.service.store.append(
            "personal", "Saved fact", extra={"session_id": target.id, "message_id": "m-source"}
        )
        runtime.service.store.set_status(fact.id, status)
    with pytest.raises(SessionProtectedError, match=fact.id):
        conv.delete_session(target.id, confirmed=True)
    assert runtime.sessions.load(target.id, archived=True).records == original


def test_session_switch_new_resume_and_rename(tmp_path):
    runtime, conv = build(tmp_path, [])
    first = runtime.ensure_session()
    conv.rename_current("First title")
    second = runtime.sessions.create()
    switched = conv.switch(second.id)
    assert switched.session.id == second.id
    conv.rename_session(second.id, "Second title")
    assert runtime.sessions.load(second.id).title() == "Second title"
    new_view = conv.switch(None)
    assert new_view.session is None and not conv.has_session
    assert first.id != second.id


def test_directory_prunes_idle_views_but_keeps_accessed_and_active_views(tmp_path):
    runtime, _ = build(tmp_path, [])
    owner = ApplicationService(runtime, runtime.service)
    created = []

    def new_channel():
        sibling = AgentRuntime(runtime.service, runtime.model, runtime.sessions)
        sibling.start()
        channel = ApplicationService(sibling, runtime.service)
        created.append(channel)
        return channel

    directory = ConversationDirectory(owner, new_channel, idle_ttl=0.03)
    assert directory.channel("a") is owner
    second = directory.channel("b")
    assert second is created[0]
    time.sleep(0.05)
    # Accessing b refreshes b and prunes the idle view a after lease release semantics.
    assert directory.channel("b") is second
    assert "a" not in directory._views and directory._views["b"] is second
    assert owner in directory._channels
    directory._submitting[second] = 1
    time.sleep(0.05)
    third = directory.channel("c")
    assert "b" in directory._views and directory._views["b"] is second
    directory._submitting.pop(second, None)
    time.sleep(0.05)
    assert directory.channel("c") is third
    assert "b" not in directory._views and directory._views["c"] is third


def test_scheduler_shutdown_wait_is_bounded(tmp_path):
    runtime, conv = build(tmp_path, [])
    runtime.model = GatedModel([AssistantTurn(content="answer")])
    scheduler = conv.scheduling
    sid = runtime.ensure_session().id
    turn = scheduler.submit("first", sid)
    try:
        assert runtime.model.entered.wait(5)
        started = time.monotonic()
        assert scheduler.shutdown(timeout=0.05) is True
        assert time.monotonic() - started < 1.0
        assert not turn.finished.is_set()
    finally:
        runtime.model.release.set()
        turn.finished.wait(5)


def test_edit_replace_wait_is_bounded_and_clears_editing(tmp_path):
    runtime, conv = build(tmp_path, [])
    runtime.model = GatedModel([AssistantTurn(content="answer")])
    scheduler = conv.scheduling
    sid = runtime.ensure_session().id
    turn = scheduler.submit("first", sid)
    try:
        assert runtime.model.entered.wait(5)
        records = runtime.sessions.load(sid).records
        message_id = next(row["id"] for row in reversed(records) if row.get("role") == "user")
        started = time.monotonic()
        with pytest.raises(ConversationError) as error:
            scheduler.replace("owner-1", message_id, "edited", sid, None, timeout=0.05)
        assert error.value.code == "edit_not_sent"
        assert time.monotonic() - started < 1.0
        assert scheduler._editing is False
    finally:
        runtime.model.release.set()
        turn.finished.wait(5)
        scheduler.shutdown(timeout=5)


def test_insert_and_promote_waits_are_bounded_and_withdraw_pending(tmp_path):
    runtime, conv = build(tmp_path, [])
    runtime.model = GatedModel([AssistantTurn(content="answer")])
    scheduler = conv.scheduling
    sid = runtime.ensure_session().id
    turn = scheduler.submit("first", sid)
    queued = scheduler.submit("second", sid)
    try:
        assert runtime.model.entered.wait(5)
        started = time.monotonic()
        with pytest.raises(ConversationError) as error:
            scheduler.insert(turn.turn_id, sid, "mid-turn", timeout=0.05)
        assert error.value.code == "insertion_unavailable"
        assert time.monotonic() - started < 1.0
        assert conv._insertion is not None and not conv._insertion._pending
        with pytest.raises(ConversationError) as promoted:
            scheduler.promote_queued(queued.turn_id, timeout=0.05)
        assert promoted.value.code == "insertion_unavailable"
        assert scheduler.conversation.find_queued(queued.turn_id) is not None
        assert not conv._insertion._pending
    finally:
        runtime.model.release.set()
        turn.finished.wait(5)
        scheduler.shutdown(timeout=5)


def test_queued_message_survives_restart_as_paused_queue(tmp_path):
    runtime, conv = build(tmp_path, [])
    session = runtime.ensure_session()
    conv.begin_turn(session.id)
    assert conv.submit_during_ask("persisted follow-up").kind == "queued"

    restarted = ConversationUseCases(runtime, runtime.sessions)
    assert restarted.restore_queue() == 1
    snapshot = restarted.queue_snapshot()
    assert [item.line for item in snapshot.items] == ["persisted follow-up"]
    assert snapshot.paused is True
    assert restarted.restore_queue() == 0  # 重复恢复不会复制同一条排队消息

    restarted.preserve_queue([("missing-session", "drop"), (session.id, "kept")])
    third = ConversationUseCases(runtime, runtime.sessions)
    assert third.restore_queue() == 1
    assert [item.line for item in third.queue_snapshot().items] == ["kept"]


def test_submit_during_running_operation_queues_instead_of_busy(tmp_path):
    runtime, conv = build(tmp_path, [AssistantTurn(content="after operation")])
    session = runtime.ensure_session()
    entered, release = threading.Event(), threading.Event()

    def hold_operation():
        with conv.scheduling.operation("status"):
            entered.set()
            release.wait(5)

    worker = threading.Thread(target=hold_operation, daemon=True)
    worker.start()
    assert entered.wait(5)
    try:
        turn = conv.scheduling.submit("queued while operation runs", session.id)
        assert conv.queue_snapshot().count == 1
        assert conv.queue_snapshot().items[0].line == turn.line == "queued while operation runs"
        assert not conv.ask_active
    finally:
        release.set()
        worker.join(5)
    deadline = time.monotonic() + 5
    while conv.queue_snapshot().count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert conv.queue_snapshot().count == 0
    active = conv.active_turn
    if active is not None:
        conv.end_turn(active.turn_id)


def test_batch_enqueue_and_dequeue_persist_once_and_requeue_persists(tmp_path, monkeypatch):
    from syvrio.backend.modules.chat import conversation as conv_module

    runtime, conv = build(tmp_path, [])
    model = GatedModel([AssistantTurn(content="done")])
    runtime.model = model
    sid = runtime.ensure_session().id
    writes: list[dict] = []
    original_write = conv_module.write_setting

    def count_writes(paths, key, value):
        if key == conv_module.QUEUE_SETTING_KEY:
            writes.append(value)
        return original_write(paths, key, value)

    monkeypatch.setattr(conv_module, "write_setting", count_writes)
    active = conv.scheduling.submit("first", sid)
    assert model.entered.wait(5)
    try:
        writes.clear()
        status, _, turns = conv.scheduling.submit_batch(
            [("a" * 32, "q1", None), ("b" * 32, "q2", None), ("c" * 32, "q3", None)],
            sid,
        )
        assert status == "queued" and len(turns) == 3
        assert len(writes) == 1
        assert writes[0] == {sid: ["q1", "q2", "q3"]}

        # 退回未注入的直接插话必须立即持久化到该会话队列。
        writes.clear()
        req = conv.insert_message(active.turn_id, "urgent direct")
        assert req is not None
        conv.request_cancel()
    finally:
        model.release.set()
        active.finished.wait(5)
    assert any(sid in entry and entry[sid][0] == "urgent direct" for entry in writes)

    # 批量出队同样只刷盘一次。
    deletes: list[str] = []
    original_delete = conv_module.delete_setting

    def count_deletes(paths, key):
        if key == conv_module.QUEUE_SETTING_KEY:
            deletes.append(key)
        return original_delete(paths, key)

    monkeypatch.setattr(conv_module, "delete_setting", count_deletes)
    writes.clear()
    batch = conv.take_next_batch()
    assert [item.line for item in batch] == ["urgent direct", "q1", "q2", "q3"]
    assert len(writes) == 0 and len(deletes) == 1
    conv.scheduling.shutdown(timeout=5)


def test_scheduling_guards_operation_start_next_and_submit_validation(tmp_path):
    runtime, conv = build(tmp_path, [AssistantTurn(content="ok")])
    scheduler = conv.scheduling
    sid_a = runtime.ensure_session().id
    sid_b = runtime.sessions.create().id

    # _start_next() 持有 _operation 或队首会话与 current_id 不匹配时不启动也不丢队列。
    conv.enqueue(sid_a, "queued-a")
    scheduler._operation = "compact"
    with scheduler._lock:
        scheduler._start_next()
    assert conv.active_turn is None and conv.queue_snapshot().count == 1
    scheduler._operation = None

    conv.switch(sid_b)
    with scheduler._lock:
        scheduler._start_next()
    assert conv.active_turn is None and conv.queue_snapshot().count == 1

    # operation() 在 yield 前因 has_queued 抛错退出，不得误触发 _start_next()。
    conv.switch(sid_a)
    conv.pause_after_undo(False)
    with pytest.raises(ConversationError) as exc:
        with scheduler.operation("switch"):
            pass
    assert exc.value.code == "busy"
    assert conv.active_turn is None and conv.queue_snapshot().count == 1

    # switch / new / undo 期间 submit 与 submit_batch 必须拒绝并返回 BUSY。
    for op in ("switch", "new", "undo"):
        scheduler._operation = op
        with pytest.raises(ConversationError) as single_err:
            scheduler.submit("blocked", sid_a)
        assert single_err.value.code == "busy"
        with pytest.raises(ConversationError) as batch_err:
            scheduler.submit_batch([("d" * 32, "blocked", None)], sid_a)
        assert batch_err.value.code == "busy"
    scheduler._operation = None

    # session_id=None 且有 _operation 或 active_turn 时禁止并发 ensure_session()。
    conv.switch(None)
    scheduler._operation = "status"
    with pytest.raises(ConversationError) as blank_err:
        scheduler.submit("orphan?", None)
    assert blank_err.value.code == "busy"
    scheduler._operation = None
    scheduler.shutdown(timeout=5)


def test_idle_undo_command_does_not_auto_launch_queued_messages(tmp_path):
    from types import SimpleNamespace

    from syvrio.backend.modules.chat.models import CommandResult

    runtime, conv = build(tmp_path, [AssistantTurn(content="should not run")])
    sid = runtime.ensure_session().id
    conv.enqueue(sid, "queued follow-up")
    conv.pause_after_undo(False)

    fake_commands = SimpleNamespace(
        parse=lambda line: ("undo", ""),
        is_mutating=lambda name, arg: True,
        changes_turn_settings=lambda name, arg: False,
        execute=lambda line, **kwargs: CommandResult("ok", "undo", "undo", "Nothing to undo."),
    )
    res = conv.scheduling.execute_command(fake_commands, "/undo", sid, True)
    assert res.status == "ok"
    assert conv.active_turn is None
    assert conv.queue_snapshot().count == 1
    conv.scheduling.shutdown(timeout=5)
