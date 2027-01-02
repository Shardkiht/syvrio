from __future__ import annotations

import json
import time
from threading import Event, Thread
from unittest.mock import Mock

import pytest

from syvrio.backend.infra.config import ChatConfig
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.modules.chat.service.context import ContextManager
from syvrio.backend.modules.memory import BackgroundMemory, MemoryContext, MemoryDraft, MemoryUpdate
from syvrio.backend.modules.memory.background import context_fill as context_fill
from syvrio.backend.modules.memory.background import distillation as distillation
from syvrio.backend.modules.memory.repo.inference import source_version
from syvrio.backend.modules.memory.repo.jobs import (
    enqueue_context_fill,
    job_key,
    read_job,
    save_job,
)
from syvrio.backend.modules.sessions.repo.store import SessionStore

pytestmark = pytest.mark.memory


def message(sessions, session, mid, text):
    sessions.append(session, {"type": "message", "role": "user", "id": mid, "content": text})


def test_compaction_enqueues_only_undistilled_originals(service, monkeypatch):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    message(owner.sessions, session, "first", "已经处理的原始消息")
    owner.sessions.advance_distilled(session, "first")
    message(owner.sessions, session, "second", "尚未处理的原始消息")
    summarizer = Mock()
    summarizer.summarize.return_value = "仅用于对话的合成摘要"
    context = ContextManager(
        ChatConfig(context_window=1000, reserve_output_tokens=100),
        summarizer,
        owner.sessions,
        owner.request_distillation,
    )
    plan = context.prepare(session, "system", "", tool_tokens=context.trigger_tokens)
    assert plan.compacted and plan.summary == summarizer.summarize.return_value
    path = job_key(service.paths, "distillation", session.id)
    assert read_job(path)["through"] == "second"

    extract = Mock(return_value=distillation.Result(memories=[]))
    monkeypatch.setattr(distillation, "ask", extract)
    assert distillation.process(service, owner.sessions, path, lambda _: False, Event())
    extract.assert_called_once()
    assert extract.call_args.args[2]["source_text"] == "尚未处理的原始消息"
    assert not read_job(path) and not owner.sessions.load(session.id).undistilled_messages()


def test_distillation_commits_each_original_source_and_empty_decision(service, monkeypatch):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    for mid, text in [("first", "我种番茄"), ("empty", "谢谢"), ("third", "我种南瓜")]:
        message(owner.sessions, session, mid, text)
    service.add(
        MemoryDraft(topic="garden", text="我种番茄"), session_id=session.id, message_id="first"
    )
    seen = []

    def extract(_service, _prompt, payload, schema):
        seen.append((payload["source_text"], payload["already_saved"]))
        return schema(
            memories=[]
            if payload["source_text"] == "谢谢"
            else [MemoryDraft(topic="garden", text=payload["source_text"])]
        )

    monkeypatch.setattr(distillation, "ask", extract)
    owner.request_distillation(session.id, "empty")
    path = job_key(service.paths, "distillation", session.id)
    assert distillation.process(service, owner.sessions, path, lambda _: True, Event()) is False
    assert not seen
    for _ in range(2):
        distillation.process(service, owner.sessions, path, lambda _: False, Event())
    assert not read_job(path)
    assert [r["id"] for r in owner.sessions.load(session.id).undistilled_messages()] == ["third"]
    BackgroundMemory(service, sessions=SessionStore(service.paths))._discover(Event())
    owner.request_distillation(session.id, "first")
    assert read_job(path)["through"] == "third"
    for _ in range(2):
        distillation.process(service, owner.sessions, path, lambda _: False, Event())
    assert [(e.text, e.source_message_id) for e in service.current_facts()] == [
        ("我种番茄", "first"),
        ("我种南瓜", "third"),
    ]
    assert [p[0] for p in seen] == ["我种番茄", "谢谢", "我种南瓜"]
    assert seen[0][1][0]["text"] == "我种番茄"
    assert not owner.sessions.load(session.id).undistilled_messages()


def test_distillation_checks_all_evidence_within_model_window_and_advances(service, monkeypatch):
    from types import SimpleNamespace

    from syvrio.backend.infra.base.tokens import estimate_tokens
    from syvrio.backend.modules.memory import RecallEntry
    from syvrio.backend.modules.memory.background import model as model

    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    message(owner.sessions, session, "large", "合成用户喜欢芍药，也喜欢薄荷。")
    message(owner.sessions, session, "next", "今天无事。")
    owner.request_distillation(session.id)
    path = job_key(service.paths, "distillation", session.id)
    window = 6000
    monkeypatch.setattr(model, "effective_context_window", lambda *_: window)
    all_evidence = [
        RecallEntry(id="m-a", text="材料一" * 5000, topic="花草"),
        RecallEntry(id="m-b", text="材料二" * 5000 + "末尾的重复证据", topic="花草"),
    ]
    monkeypatch.setattr(service, "recall", lambda *_args, **_kwargs: all_evidence)
    parts = []

    def complete(_, messages, **kwargs):
        assert "max_tokens" not in kwargs
        prompt, content = [item["content"] for item in messages]
        assert estimate_tokens(prompt + content) + model.MESSAGE_OVERHEAD + 256 <= window
        data = json.loads(content)
        if "source_text" in data:
            assert not data["recalled"]
            memories = (
                [
                    {"text": "合成用户喜欢芍药", "topic": "花草"},
                    {"text": "合成用户喜欢薄荷", "topic": "花草"},
                ]
                if data["source_text"].endswith("薄荷。")
                else []
            )
            result = {"memories": memories}
        else:
            if data["candidate"]["text"].endswith("薄荷"):
                parts.extend(data["evidence"])
            result = {
                "exclude": any("末尾的重复证据" in row["content"] for row in data["evidence"])
                and data["candidate"]["text"].endswith("芍药")
            }
        msg = SimpleNamespace(content=json.dumps(result, ensure_ascii=False))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    monkeypatch.setattr(model, "complete", complete)
    for _ in range(2):
        assert distillation.process(service, owner.sessions, path, lambda _: False, Event())
    assert len(parts) > 2
    for index, row in enumerate(all_evidence):
        fragments = [
            piece["content"]
            for piece in parts
            if (piece["group"], piece["index"]) == ("recalled", index)
        ]
        assert "".join(fragments) == model.encode_payload(row.model_dump(exclude_none=True))
    assert [entry.text for entry in service.current_facts()] == ["合成用户喜欢薄荷"]
    assert not owner.sessions.load(session.id).undistilled_messages() and not read_job(path)


def test_distillation_rolls_back_facts_if_cursor_write_fails(service, monkeypatch):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    message(owner.sessions, session, "first", "我养猫和狗")
    owner.request_distillation(session.id)
    path = job_key(service.paths, "distillation", session.id)
    monkeypatch.setattr(
        distillation,
        "ask",
        lambda *_: distillation.Result(
            memories=[
                MemoryDraft(topic="pets", text="养猫"),
                MemoryDraft(topic="pets", text="养狗"),
            ]
        ),
    )
    advance = owner.sessions.advance_distilled

    def fail_after_append(*args):
        advance(*args)
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(owner.sessions, "advance_distilled", fail_after_append)
        with pytest.raises(OSError):
            distillation.process(service, owner.sessions, path, lambda _: False, Event())
    assert read_job(path)
    assert not service.current_facts()
    assert [r["id"] for r in owner.sessions.load(session.id).undistilled_messages()] == ["first"]
    distillation.process(service, owner.sessions, path, lambda _: False, Event())
    assert len(service.current_facts()) == 2
    assert not owner.sessions.load(session.id).undistilled_messages()


def test_distillation_merges_drafts_when_memories_change_during_generation(service, monkeypatch):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    message(owner.sessions, session, "source", "我种薄荷")
    owner.request_distillation(session.id)
    path = job_key(service.paths, "distillation", session.id)

    def extract(*_args, **_kwargs):
        service.note("我种番茄", topic="garden")
        return distillation.Result(
            memories=[
                MemoryDraft(topic="garden", text="我种薄荷"),
                MemoryDraft(topic="garden", text="我种番茄"),
            ]
        )

    monkeypatch.setattr(distillation, "ask", extract)
    assert distillation.process(service, owner.sessions, path, lambda _: False, Event())
    assert sorted(fact.text for fact in service.current_facts()) == ["我种番茄", "我种薄荷"]
    assert not owner.sessions.load(session.id).undistilled_messages()
    assert not read_job(path)


def test_background_job_stops_after_failure_limit(service, monkeypatch):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    owner.max_job_failures = 2
    session = owner.sessions.create()
    message(owner.sessions, session, "source", "我种薄荷")
    owner.request_distillation(session.id)
    path = job_key(service.paths, "distillation", session.id)
    calls = []

    def fail(*_args, **_kwargs):
        calls.append(1)
        raise RuntimeError("synthetic background failure")

    monkeypatch.setattr(distillation, "ask", fail)
    stop = Event()
    assert owner._run_job("distillation", path, stop) is False
    first = read_job(path)
    assert first["failures"] == 1 and first["retry_at"] > 0 and "state" not in first
    with transaction(service.paths):
        job = read_job(path)
        job["retry_at"] = 0
        save_job(path, job)
    assert owner._run_job("distillation", path, stop) is False
    terminal = read_job(path)
    assert terminal["failures"] == 2 and terminal["state"] == "failed" and terminal["retry_at"] == 0
    assert owner._run_job("distillation", path, stop) is False
    assert len(calls) == 2


def test_background_stop_has_bounded_join_timeout(service):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    release = Event()
    thread = Thread(target=lambda: release.wait(5), name="synthetic-background")
    thread.start()
    owner._stop = Event()
    owner._threads = [thread]
    started = time.monotonic()
    owner.stop(timeout=0.05)
    elapsed = time.monotonic() - started
    try:
        assert elapsed < 1.0
        assert thread.is_alive()
    finally:
        release.set()
        thread.join(5)


def test_distilling_revoked_user_message_cannot_publish(service, monkeypatch):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    message(owner.sessions, session, "gone", "原话")
    owner.request_distillation(session.id)
    path = job_key(service.paths, "distillation", session.id)

    def deleted(*_):
        owner.sessions.delete(session.id)
        return distillation.Result(memories=[MemoryDraft(topic="t", text="不应写入")])

    monkeypatch.setattr(distillation, "ask", deleted)
    distillation.process(service, owner.sessions, path, lambda _: False, Event())
    assert not owner.sessions.exists(session.id) and not service.current_facts()
    distillation.process(service, owner.sessions, path, lambda _: False, Event())
    assert not read_job(path)


def test_context_fill_only_empty_fields_and_quote_grounding(service, monkeypatch):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    message(owner.sessions, session, "source", "2024年在杭州参观。当时开心，现在回想很遗憾。")
    fact = service.add(
        MemoryDraft(topic="travel", text="参观展览", context=MemoryContext(location="杭州")),
        session_id=session.id,
        message_id="source",
    )
    enqueue_context_fill(service.paths, fact.id, source_version(fact))
    path = job_key(service.paths, "context", fact.id)
    calls = []

    def extract(_, prompt, payload, schema):
        calls.append(payload)
        return schema(
            location="苏州",
            event_time="2024",
            emotion={
                "event": "开心",
                "recollection": "很遗憾",
                "unspecified": "天马行空",
            },
        )

    monkeypatch.setattr(context_fill, "ask", extract)
    context_fill.fill(service, path, Event())
    context_fill.fill(service, path, Event())
    assert len(calls) == 1
    assert calls[0]["confirmed_fact"] == fact.text
    assert calls[0]["source"]["content"].startswith("2024年")
    assert service.store.find(fact.id).context.model_dump(exclude_none=True) == {
        "event_time": "2024",
        "location": "杭州",
        "emotion": {"event": "开心", "recollection": "很遗憾"},
    }


@pytest.mark.parametrize("changed", [True, False])
def test_context_no_overwrite_when_version_changes_or_transient_error_retries(
    service, monkeypatch, changed
):
    fact = service.add(MemoryDraft(topic="t", text="我的正式记忆"))
    enqueue_context_fill(service.paths, fact.id, source_version(fact))
    path = job_key(service.paths, "context", fact.id)

    def extract(*_):
        if changed:
            service.apply(
                updates=[MemoryUpdate(id=fact.id, context=MemoryContext(location="新地点"))]
            )
            return MemoryContext(location="旧地点", event_time="2020")
        raise TimeoutError

    monkeypatch.setattr(context_fill, "ask", extract)
    if changed:
        context_fill.fill(service, path, Event())
    else:
        with pytest.raises(TimeoutError):
            context_fill.fill(service, path, Event())
    actual = service.store.find(fact.id)
    assert actual.text == "我的正式记忆"
    assert (actual.context.model_dump(exclude_none=True) if actual.context else {}) == (
        {"location": "新地点"} if changed else {}
    )
    if changed:
        assert not read_job(path)
    else:
        remaining = read_job(path)
        assert remaining is not None and "context" not in remaining


def test_context_fill_transient_error_uses_backoff_and_validation_error_degrades(
    service, monkeypatch
):
    from pydantic import ValidationError

    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    fact = service.add(MemoryDraft(topic="t", text="我的正式记忆"))
    enqueue_context_fill(service.paths, fact.id, source_version(fact))
    path = job_key(service.paths, "context", fact.id)

    def transient(*_):
        raise TimeoutError("upstream timeout")

    monkeypatch.setattr(context_fill, "ask", transient)
    assert owner._run_job("context", path, Event()) is False
    failed = read_job(path)
    assert failed is not None
    assert failed["failures"] == 1 and failed["retry_at"] > 0
    assert failed["error"] == "TimeoutError"
    assert "context" not in failed
    assert service.store.find(fact.id).context is None

    def invalid(*_):
        MemoryContext.model_validate_json('{"location": 123}')

    monkeypatch.setattr(context_fill, "ask", invalid)
    with pytest.raises(ValidationError):
        invalid()
    context_fill.fill(service, path, Event())
    assert not read_job(path)
    assert service.store.find(fact.id).context is None


def test_transactional_event_keeps_bad_tail_and_discards_rolled_back_projection(service):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    message(owner.sessions, session, "m", "hello")
    before = owner.sessions.load(session.id).records
    with pytest.raises(RuntimeError), transaction(service.paths):
        owner.sessions.advance_distilled(session, "m")
        raise RuntimeError
    assert owner.sessions.load(session.id).records == before
    owner.sessions.advance_distilled(session, "m")
    assert not owner.sessions.load(session.id).undistilled_messages()


def test_resident_startup_retries_durable_session_without_open_client(service, monkeypatch):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    message(owner.sessions, session, "m", "一个合成事实")
    called = Event()
    release = Event()

    def extract(*_):
        called.set()
        assert release.wait(5)
        return distillation.Result(memories=[MemoryDraft(topic="t", text="一个合成事实")])

    monkeypatch.setattr(distillation, "ask", extract)
    owner.start()
    try:
        assert called.wait(5)
        # 响应缓慢的供应商不能长期占用写锁或阻塞其他会话。
        saved = Event()
        thread = Thread(
            target=lambda: (service.add(MemoryDraft(topic="t", text="另一事实")), saved.set())
        )
        thread.start()
        try:
            assert saved.wait(4)
        finally:
            release.set()
            thread.join(5)
        import time

        until = time.monotonic() + 6
        while owner.sessions.load(session.id).undistilled_messages() and time.monotonic() < until:
            owner.wake()
            time.sleep(0.025)
        assert not owner.sessions.load(session.id).undistilled_messages()
    finally:
        release.set()
        owner.stop()


@pytest.mark.parametrize("transactional", [False, True])
def test_original_calendar_day_drives_background_distillation_and_source_lookup(
    service, monkeypatch, transactional
):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    row = {
        "type": "message",
        "role": "user",
        "id": "source",
        "at": "2024-03-01T00:10:00+08:00",
        "content": "昨天参加了展览，去年也来过。当时很惊喜。",
    }
    if transactional:
        owner.sessions.append_event_transactionally(session, row)
    else:
        owner.sessions.append(session, row)
    fresh = owner.sessions.load(session.id, include_reasoning=False).undistilled_messages()[0]
    assert fresh["at"].startswith("2024-02-29T16:10:00")
    assert fresh["original_local_date"] == "2024-03-01"

    def extract(_, prompt, payload, schema):
        assert payload["original_local_date"] == "2024-03-01"
        assert payload["relative_dates"] == {"昨天": "2024-02-29", "去年": "2023"}
        return schema(
            memories=[
                MemoryDraft(
                    text="参加展览",
                    topic="events",
                    context=MemoryContext(
                        event_time=payload["relative_dates"]["昨天"],
                        emotion={"event": "很惊喜", "recollection": "惴惴不安"},
                    ),
                )
            ]
        )

    monkeypatch.setattr(distillation, "ask", extract)
    owner.request_distillation(session.id)
    path = job_key(service.paths, "distillation", session.id)
    distillation.process(service, owner.sessions, path, lambda _: False, Event())
    entry = service.current_facts()[0]
    assert entry.context.event_time == "2024-02-29"
    assert entry.context.emotion.model_dump(exclude_none=True) == {"event": "很惊喜"}
    assert service.read_memory_source(entry.id)["message"]["original_local_date"] == "2024-03-01"


def test_server_clock_never_supplies_an_unknown_user_timezone(service, monkeypatch):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    owner.sessions.append(
        session,
        {
            "type": "message",
            "role": "user",
            "id": "no-offset",
            "content": "我昨天搬家了",
            "original_local_date": "2099-01-01",
        },
    )

    def extract(_, _prompt, data, schema):
        assert not {"original_local_date", "relative_dates"}.intersection(data)
        return schema(memories=[])

    monkeypatch.setattr(distillation, "ask", extract)
    owner.request_distillation(session.id)
    distillation.process(
        service,
        owner.sessions,
        job_key(service.paths, "distillation", session.id),
        lambda _: False,
        Event(),
    )
    assert "original_local_date" not in service.session_query.user_message(session.id, "no-offset")


def test_edited_pending_confirmation_enqueues_once_and_reuses_context_after_disk_error(
    service, monkeypatch
):
    old = service.create_pending(
        MemoryDraft(text="候选正文", topic="diary", context=MemoryContext(location="旧地点")),
        "地点对吗？",
        [],
    )
    memory = service.approve(old.id, "我在杭州看展")
    assert service.approve(old.id, "我在杭州看展").id == memory.id and not service.pending()
    assert memory.context is None
    path = job_key(service.paths, "context", memory.id)
    calls = []

    def extract(_, prompt, data, schema):
        calls.append(data["confirmed_fact"])
        return schema(location="杭州")

    monkeypatch.setattr(context_fill, "ask", extract)
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise OSError("synthetic disk error")

        patch.setattr(service, "apply", fail)
        with pytest.raises(OSError):
            context_fill.fill(service, path, Event())
    assert read_job(path)["context"] == {"location": "杭州"}
    enqueue_context_fill(service.paths, memory.id, source_version(memory))
    context_fill.fill(service, path, Event())
    assert service.store.find(memory.id).context.location == "杭州"
    assert calls == ["我在杭州看展"]


def test_shutdown_waits_for_inflight_worker_before_new_owner_can_resume(service, monkeypatch):
    from time import monotonic, sleep

    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    message(owner.sessions, session, "m", "关闭时的请求")
    entered, release, stopping, stopped = Event(), Event(), Event(), Event()

    def blocked(*_):
        entered.set()
        assert release.wait(5)
        raise TimeoutError("old provider")

    monkeypatch.setattr(distillation, "ask", blocked)
    owner.start()
    try:
        assert entered.wait(4)

        def shutdown():
            stopping.set()
            owner.stop()
            stopped.set()

        task = Thread(target=shutdown)
        task.start()
        assert stopping.wait(2)
        assert not stopped.wait(1.1)
        release.set()
        assert stopped.wait(3)
        task.join(2)
        path = job_key(service.paths, "distillation", session.id)
        assert "retry_at" not in read_job(path)
        assert owner.sessions.load(session.id).needs_consolidation()
        monkeypatch.setattr(distillation, "ask", lambda *args: distillation.Result(memories=[]))
        restarted = BackgroundMemory(service, sessions=SessionStore(service.paths))
        restarted.start()
        try:
            until = monotonic() + 5
            while read_job(path) and monotonic() < until:
                sleep(0.03)
            assert not read_job(path)
            assert not owner.sessions.load(session.id).needs_consolidation()
        finally:
            restarted.stop()
    finally:
        release.set()
        owner.stop()


def test_background_ask_handles_truncation_and_empty_responses_without_max_tokens(
    service, monkeypatch
):
    from types import SimpleNamespace

    from syvrio.backend.modules.memory import Assessment
    from syvrio.backend.modules.memory.background import model as model

    calls = []
    responses = iter(
        [
            SimpleNamespace(
                usage=SimpleNamespace(
                    completion_tokens=1800,
                    completion_tokens_details=SimpleNamespace(reasoning_tokens=1800),
                ),
                choices=[
                    SimpleNamespace(finish_reason="length", message=SimpleNamespace(content=""))
                ],
            ),
            SimpleNamespace(
                choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=""))]
            ),
            SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason="stop", message=SimpleNamespace(content='{"suggestions":[]}')
                    )
                ]
            ),
            SimpleNamespace(
                choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=""))]
            ),
            SimpleNamespace(
                choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=""))]
            ),
        ]
    )

    def complete(config, messages, **kwargs):
        assert "max_tokens" not in kwargs
        calls.append(messages)
        return next(responses)

    monkeypatch.setattr(model, "complete", complete)
    with pytest.raises(model.BackgroundOutputTruncated) as truncated:
        model.ask(service.config, "prompt", {"target": "x"}, Assessment)
    assert "finish_reason=length" in str(truncated.value)
    assert "reasoning_tokens=1800" in str(truncated.value)

    # 偶发空正文（非长度截断）原地重试一次成功。
    recovered = model.ask(service.config, "prompt", {"target": "x"}, Assessment)
    assert recovered.suggestions == []

    # 连续两次空正文抛出明确的 BackgroundOutputTruncated，而非 Pydantic EOF。
    with pytest.raises(model.BackgroundOutputTruncated, match="empty response"):
        model.ask(service.config, "prompt", {"target": "x"}, Assessment)
    assert len(calls) == 5


def test_background_ask_extracts_wrapped_json_and_repairs_validation_error(service, monkeypatch):
    from types import SimpleNamespace

    from syvrio.backend.modules.memory import Result
    from syvrio.backend.modules.memory.background import model as model

    sent_messages = []
    responses = iter(
        [
            '分析完毕，结果如下：\n```json\n{"memories":[{"text":"喜欢乌龙茶","topic":"饮食"}]}\n```\n以上。',
            '{"memories":[{"text":"缺 topic"}]}',
            '{"memories":[{"text":"已修正","topic":"饮食"}]}',
        ]
    )

    def complete(config, messages, **kwargs):
        assert "max_tokens" not in kwargs
        sent_messages.append(messages)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop", message=SimpleNamespace(content=next(responses))
                )
            ]
        )

    monkeypatch.setattr(model, "complete", complete)
    wrapped = model.ask(service.config, "prompt", {"source_text": "x"}, Result)
    assert [(m.text, m.topic) for m in wrapped.memories] == [("喜欢乌龙茶", "饮食")]
    assert len(sent_messages) == 1

    repaired = model.ask(service.config, "prompt", {"source_text": "y"}, Result)
    assert [(m.text, m.topic) for m in repaired.memories] == [("已修正", "饮食")]
    assert len(sent_messages) == 3
    assert sent_messages[2][-2]["role"] == "assistant"
    assert "校验错误" in sent_messages[2][-1]["content"]


def test_background_schedule_toggles_and_intervals_persist_and_gate_tasks(service):
    from syvrio.backend.infra.config import load_config, write_config

    entry = service.paths.config_file
    assert entry is not None
    write_config(entry, service.config)
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))

    # 关闭 Dream 自动运行并调整周期为 24 小时
    status = owner.update_schedule("dream", enabled=False, interval_hours=24)
    assert status["dream"]["enabled"] is False
    assert status["dream"]["interval_hours"] == 24.0

    # 关闭 Maintenance 自动扫描后 due() 不因超时触发，但手动排队仍可执行
    status = owner.update_schedule("maintenance", enabled=False, interval_hours=72)
    assert status["maintenance"]["enabled"] is False
    assert status["maintenance"]["interval_hours"] == 72.0
    assert owner.maintenance.due(10**12) is False
    owner.request_maintenance()
    assert owner.maintenance.due(0) is True

    # 关闭 Distillation 后不再自动入队
    status = owner.update_schedule("distillation", enabled=False)
    assert status["distillation"]["enabled"] is False
    session = owner.sessions.create()
    message(owner.sessions, session, "m1", "测试内容")
    owner.request_distillation(session.id)
    assert read_job(job_key(service.paths, "distillation", session.id)) is None

    reloaded = load_config(entry)
    assert reloaded.chat.auto_reflect is False
    assert reloaded.chat.dream_auto_interval_hours == 24.0
    assert reloaded.maintenance.enabled is False
    assert reloaded.maintenance.interval_hours == 72.0
    assert reloaded.distillation.enabled is False


def test_background_schedule_supports_explicit_next_at_and_custom_interval(service):
    from syvrio.backend.infra.config import load_config, write_config

    entry = service.paths.config_file
    assert entry is not None
    write_config(entry, service.config)
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))

    target_dream = 1_900_000_000.0
    status = owner.update_schedule("dream", enabled=True, interval_hours=120, next_at=target_dream)
    assert status["dream"]["enabled"] is True
    assert status["dream"]["interval_hours"] == 120.0
    assert status["dream"]["next_at"] == target_dream

    # 仅调整下一次开始日期，不改动周期配置
    updated_dream = 1_900_086_400.0
    status = owner.update_schedule("dream", next_at=updated_dream)
    assert status["dream"]["interval_hours"] == 120.0
    assert status["dream"]["next_at"] == updated_dream

    # Maintenance 同样支持显式指定 next_at 与自定义间隔（例如每 2 个月 = 1440 小时）
    target_maint = 1_900_172_800.0
    status = owner.update_schedule(
        "maintenance", enabled=True, interval_hours=1440, next_at=target_maint
    )
    assert status["maintenance"]["interval_hours"] == 1440.0
    assert status["maintenance"]["next_at"] == target_maint

    reloaded = load_config(entry)
    assert reloaded.chat.dream_auto_interval_hours == 120.0
    assert reloaded.maintenance.interval_hours == 1440.0


def test_background_ask_uses_readonly_web_search_to_verify_facts(service, monkeypatch):
    from types import SimpleNamespace

    from syvrio.backend.modules.memory import Result
    from syvrio.backend.modules.memory.background import model

    search_calls: list[dict] = []

    class FakeRouter:
        order = ("open_websearch",)
        registry = {"open_websearch": object()}

    monkeypatch.setattr(model, "build_search_router", lambda *_args, **_kwargs: FakeRouter())
    monkeypatch.setattr(
        model,
        "run_tool_search",
        lambda _router, _cfg, arguments: (
            search_calls.append(arguments)
            or {
                "ok": True,
                "results": [{"title": "官方发布说明", "snippet": "已于 2026 年停止维护"}],
            }
        ),
    )

    llm_calls: list[tuple[list[dict], dict]] = []

    def complete(config, messages, **kwargs):
        llm_calls.append((list(messages), dict(kwargs)))
        if len(llm_calls) == 1:
            assert "tools" in kwargs
            assert {t["function"]["name"] for t in kwargs["tools"]} == {"web_search"}
            schema = kwargs["tools"][0]["function"]["parameters"]["properties"]
            assert "objective" in schema
            assert "limit" in schema and "max_results" not in schema
            tool_call = SimpleNamespace(
                id="call_verify_1",
                function=SimpleNamespace(
                    name="web_search",
                    arguments='{"query":"某框架 2026 维护状态"}',
                ),
            )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason="tool_calls",
                        message=SimpleNamespace(content="", tool_calls=[tool_call]),
                    )
                ]
            )
        assert any(m.get("role") == "tool" and "停止维护" in m.get("content", "") for m in messages)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(
                        content='{"memories":[{"text":"用户关注的框架已于 2026 年停止维护","topic":"技术"}]}',
                        tool_calls=None,
                    ),
                )
            ]
        )

    monkeypatch.setattr(model, "complete", complete)
    with model.verification_scope(service.paths):
        result = model.ask(
            service.config, "prompt", {"source_text": "核实框架状态"}, Result, allow_search=True
        )
    assert len(search_calls) == 1
    assert search_calls[0]["query"] == "某框架 2026 维护状态"
    assert [(m.text, m.topic) for m in result.memories] == [
        ("用户关注的框架已于 2026 年停止维护", "技术")
    ]


def test_background_ask_degrades_gracefully_when_search_fails_or_disabled(service, monkeypatch):
    from types import SimpleNamespace

    from syvrio.backend.modules.memory import Result
    from syvrio.backend.modules.memory.background import model

    class FakeRouter:
        order = ("open_websearch",)
        registry = {"open_websearch": object()}

    monkeypatch.setattr(model, "build_search_router", lambda *_args, **_kwargs: FakeRouter())

    def broken_search(*_args, **_kwargs):
        raise RuntimeError("search timeout")

    monkeypatch.setattr(model, "run_tool_search", broken_search)

    # 1. 搜索失败时把错误返回给模型，仍能继续输出合法结构化 JSON
    seen_calls = 0

    def complete_with_failure(config, messages, **kwargs):
        nonlocal seen_calls
        seen_calls += 1
        if seen_calls == 1:
            call = SimpleNamespace(
                id="call_fail_1",
                function=SimpleNamespace(name="web_search", arguments='{"query":"test"}'),
            )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason="tool_calls",
                        message=SimpleNamespace(content="", tool_calls=[call]),
                    )
                ]
            )
        tool_msg = next(m for m in messages if m.get("role") == "tool")
        assert "search timeout" in tool_msg["content"]
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content='{"memories":[]}', tool_calls=None),
                )
            ]
        )

    monkeypatch.setattr(model, "complete", complete_with_failure)
    with model.verification_scope(service.paths):
        out = model.ask(service.config, "prompt", {"source_text": "x"}, Result, allow_search=True)
    assert out.memories == []

    # 2. 默认不自动挂载后台搜索（即使配置了供应商），且禁用搜索时也直接走 json_object 模式
    disabled_kwargs: list[dict] = []

    def complete_disabled(config, messages, **kwargs):
        disabled_kwargs.append(dict(kwargs))
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content='{"memories":[]}'),
                )
            ]
        )

    monkeypatch.setattr(model, "complete", complete_disabled)
    with model.verification_scope(service.paths):
        out_default = model.ask(service.config, "prompt", {"source_text": "default"}, Result)
    assert out_default.memories == []

    service.config.search.providers = []
    out2 = model.ask(service.config, "prompt", {"source_text": "y"}, Result, allow_search=True)
    assert out2.memories == []
    assert disabled_kwargs == [
        {"api_key": None, "response_format": {"type": "json_object"}},
        {"api_key": None, "response_format": {"type": "json_object"}},
    ]


def test_background_ask_records_llm_usage(service, monkeypatch):
    from types import SimpleNamespace

    from syvrio.backend.infra.persistence.llm_usage import summarize_llm_usage
    from syvrio.backend.modules.memory.background import model as model
    from syvrio.backend.modules.memory.models import Title

    calls = 0

    def fake_complete(config, messages, **kwargs):
        nonlocal calls
        calls += 1
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content='{"title":"测试标题"}' if calls == 2 else ""),
                )
            ],
            usage={"prompt_tokens": 120, "completion_tokens": 30},
        )

    service.initialize_files()
    monkeypatch.setattr(model, "complete", fake_complete)
    out = model.ask(service.config, "prompt", {"question": "hi"}, Title, paths=service.paths)
    assert out.title == "测试标题"
    assert calls == 2

    summary = summarize_llm_usage(service.paths, range_name="all")
    assert summary["total"] == {
        "prompt_tokens": 240,
        "completion_tokens": 60,
        "total_tokens": 300,
        "requests": 2,
    }
    assert summary["by_source"] == [
        {
            "source": "title",
            "prompt_tokens": 240,
            "completion_tokens": 60,
            "total_tokens": 300,
            "requests": 2,
        }
    ]
