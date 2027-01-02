"""后台记忆任务单条失败跳过、脱敏状态文案与失败事件。"""

from __future__ import annotations

from threading import Event

import pytest

from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.modules.memory import BackgroundMemory, Dream, MemoryDraft
from syvrio.backend.modules.memory.background import distillation as distillation
from syvrio.backend.modules.memory.background import dream as dream_module
from syvrio.backend.modules.memory.background.model import failure_message
from syvrio.backend.modules.memory.repo.jobs import job_key, read_job, save_job
from syvrio.backend.modules.sessions.repo.store import SessionStore

pytestmark = pytest.mark.memory


def message(sessions, session, mid, text):
    sessions.append(session, {"type": "message", "role": "user", "id": mid, "content": text})


def test_distillation_skips_single_bad_draft_and_still_advances(service, monkeypatch):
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
                MemoryDraft(topic="pets", text="好草稿"),
                MemoryDraft(topic="pets", text="坏草稿"),
            ]
        ),
    )
    original_add = service.add

    def selective_add(draft, **kwargs):
        if draft.text == "坏草稿":
            raise ValueError("synthetic invalid draft")
        return original_add(draft, **kwargs)

    events: list[str] = []
    monkeypatch.setattr(distillation, "record_event", lambda event, error: events.append(event))
    monkeypatch.setattr(service, "add", selective_add)
    assert distillation.process(service, owner.sessions, path, lambda _: False, Event())
    assert [fact.text for fact in service.current_facts()] == ["好草稿"]
    assert not owner.sessions.load(session.id).undistilled_messages()
    assert "distillation.draft_skipped" in events


def test_dream_skips_failed_proposal_and_records_event(service, monkeypatch):
    first = service.add(MemoryDraft(topic="notes", text="First evidence"))
    engine = Dream(service)
    engine.request()
    calls: list[str] = []

    def generate(_, prompt, data, schema):
        calls.append(prompt)
        if prompt == dream_module.PROFILE:
            return schema(summary="# Profile\nSynthetic.")
        return schema(
            proposals=[
                {"kind": "interest", "text": "坏提案", "source_ids": [first.id]},
                {"kind": "interest", "text": "好提案", "source_ids": [first.id]},
            ]
        )

    original = service.propose_inference_with_status

    def selective_propose(text, source_ids, kind, *, evidence_commit=None):
        if "坏提案" in text:
            raise ValueError("synthetic bad proposal")
        return original(text, source_ids, kind, evidence_commit=evidence_commit)

    events: list[str] = []
    monkeypatch.setattr(dream_module, "ask", generate)
    monkeypatch.setattr(dream_module, "record_event", lambda event, error: events.append(event))
    monkeypatch.setattr(service, "propose_inference_with_status", selective_propose)
    for _ in range(10):
        if engine.status()["state"] != "queued":
            break
        engine.step(Event())
    status = engine.status()
    assert status["state"] == "completed"
    assert status["proposed"] == 1
    texts = {item.text for item in service.list_inferences()}
    assert texts == {"好提案"}
    assert "reflection.proposal_skipped" in events
    assert calls == [dream_module.PROFILE, dream_module.INFER]


def test_failure_message_drops_raw_error_and_is_persisted(service, monkeypatch):
    raw = "RAW-SECRET provider payload"
    timeout_message = failure_message(TimeoutError(raw), "Dream")
    assert timeout_message == (
        "Dream timed out waiting for the model. Check the provider connection and retry."
    )
    assert raw not in timeout_message
    truncated = failure_message(ValueError(raw), "Maintenance")
    assert raw not in truncated and "Maintenance" in truncated

    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    owner.max_job_failures = 1
    session = owner.sessions.create()
    message(owner.sessions, session, "source", "我种薄荷")
    owner.request_distillation(session.id)
    path = job_key(service.paths, "distillation", session.id)

    def fail(*_args, **_kwargs):
        raise TimeoutError(raw)

    monkeypatch.setattr(distillation, "ask", fail)
    assert owner._run_job("distillation", path, Event()) is False
    terminal = read_job(path)
    assert terminal["state"] == "failed"
    expected = failure_message(TimeoutError(raw), "Memory distillation")
    assert terminal["message"] == expected
    assert raw not in terminal["message"]
    status = owner.distillation_status()
    assert status.get("message") == expected


def test_distillation_clears_stale_failures_pairs_status_and_propagates_storage_errors(
    service, monkeypatch
):
    import sqlite3

    from syvrio.backend.modules.memory.repo.jobs import save_job

    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    s1 = owner.sessions.create()
    s2 = owner.sessions.create()
    message(owner.sessions, s1, "m1", "第一句")
    message(owner.sessions, s1, "m2", "第二句")
    message(owner.sessions, s2, "m1", "另一会话")
    owner.request_distillation(s1.id)
    owner.request_distillation(s2.id)
    p1 = job_key(service.paths, "distillation", s1.id)
    p2 = job_key(service.paths, "distillation", s2.id)

    # 1. distillation_status() 必须成对记录 (error, message)，不得混拼不同任务的字段。
    save_job(
        p1,
        {
            "id": s1.id,
            "through": "m2",
            "failures": 2,
            "retry_at": 9999999999.0,
            "error": "TimeoutError",
            "message": "timeout detail",
        },
    )
    save_job(
        p2,
        {
            "id": s2.id,
            "through": "m1",
            "failures": 1,
            "retry_at": 9999999999.0,
            "error": "ValueError",
        },
    )
    paired = owner.distillation_status()
    assert (paired["error"], paired["message"]) in {
        ("TimeoutError", "timeout detail"),
        ("ValueError", None),
    }

    # 2. 单条推进成功后（仍有后续消息），必须清掉旧 failures/retry_at/error/message。
    monkeypatch.setattr(distillation, "ask", lambda *_: distillation.Result(memories=[]))
    assert distillation.process(service, owner.sessions, p1, lambda _: False, Event()) is True
    remaining = read_job(p1)
    assert remaining is not None
    for stale in ("failures", "retry_at", "error", "message", "state"):
        assert stale not in remaining

    # 3. retry_failed_distillation() 清理旧失败字段与 state。
    save_job(
        p2,
        {
            "id": s2.id,
            "through": "m1",
            "state": "failed",
            "failures": 3,
            "retry_at": 9999999999.0,
            "error": "TimeoutError",
            "message": "old failure",
        },
    )
    after_retry = owner.retry_failed_distillation()
    assert after_retry["failed"] == 0
    assert after_retry["error"] is None and after_retry["message"] is None
    job2 = read_job(p2)
    assert job2 is not None and not any(
        k in job2 for k in ("state", "failures", "retry_at", "error", "message")
    )

    # 4. 存储异常（sqlite3.Error / OSError）不得被 distillation 或 dream 当成单条坏草稿跳过。
    monkeypatch.setattr(
        distillation,
        "ask",
        lambda *_: distillation.Result(memories=[MemoryDraft(topic="pets", text="存盘失败测试")]),
    )
    monkeypatch.setattr(
        service,
        "add",
        lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")),
    )
    with pytest.raises(sqlite3.OperationalError):
        distillation.process(service, owner.sessions, p2, lambda _: False, Event())

    monkeypatch.undo()
    first = service.add(MemoryDraft(topic="notes", text="Evidence for dream storage error"))
    engine = Dream(service)
    engine.request()

    def gen(_, prompt, data, schema):
        if prompt == dream_module.PROFILE:
            return schema(summary="# Profile")
        return schema(proposals=[{"kind": "interest", "text": "新提案", "source_ids": [first.id]}])

    monkeypatch.setattr(dream_module, "ask", gen)
    engine.step(Event())  # profile phase
    monkeypatch.setattr(
        service,
        "propose_inference_with_status",
        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")),
    )
    with pytest.raises(OSError, match="disk full"):
        engine.step(Event())


def test_distillation_request_preserves_backoff_and_failure_fields(service):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    session = owner.sessions.create()
    message(owner.sessions, session, "m1", "第一句")
    owner.request_distillation(session.id)
    path = job_key(service.paths, "distillation", session.id)
    save_job(
        path,
        {
            "id": session.id,
            "through": "m1",
            "failures": 3,
            "retry_at": 123456.0,
            "state": "failed",
            "error": "TimeoutError",
            "message": "timeout detail",
        },
    )
    message(owner.sessions, session, "m2", "第二句")
    owner.request_distillation(session.id)
    assert read_job(path) == {
        "id": session.id,
        "through": "m2",
        "failures": 3,
        "retry_at": 123456.0,
        "state": "failed",
        "error": "TimeoutError",
        "message": "timeout detail",
    }


def test_distillation_failure_is_counted_when_new_message_advances_through(service, monkeypatch):
    owner = BackgroundMemory(service, sessions=SessionStore(service.paths))
    owner.max_job_failures = 2
    session = owner.sessions.create()
    message(owner.sessions, session, "m1", "我种薄荷")
    owner.request_distillation(session.id)
    path = job_key(service.paths, "distillation", session.id)
    calls = []

    def fail_after_advance(*_args, **_kwargs):
        index = len(calls)
        calls.append(index)
        message(owner.sessions, session, f"late{index}", f"后续消息{index}")
        owner.request_distillation(session.id)
        raise TimeoutError("synthetic transient failure")

    monkeypatch.setattr(distillation, "ask", fail_after_advance)
    stop = Event()
    assert owner._run_job("distillation", path, stop) is False
    first = read_job(path)
    assert first["through"] == "late0"
    assert first["failures"] == 1 and first["retry_at"] > 0 and "state" not in first
    with transaction(service.paths):
        retrying = read_job(path)
        retrying["retry_at"] = 0
        save_job(path, retrying)
    assert owner._run_job("distillation", path, stop) is False
    terminal = read_job(path)
    assert terminal["through"] == "late1"
    assert terminal["failures"] == 2 and terminal["state"] == "failed" and terminal["retry_at"] == 0
    assert owner._run_job("distillation", path, stop) is False
    assert len(calls) == 2
