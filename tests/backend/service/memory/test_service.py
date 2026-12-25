from __future__ import annotations

import sqlite3

import pytest

from syvrio.backend.infra.config import Config, LLMConfig, RetrievalConfig
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.modules.memory import (
    Candidate,
    ExtractionResult,
    MemoryContext,
    MemoryCorrection,
    MemoryDraft,
    MemoryService,
    MemoryUseCases,
    PendingItem,
    StaticExtractor,
)
from syvrio.backend.modules.sessions.repo.store import SessionStore
from syvrio.backend.modules.system import provision_vault as initialize_vault
from tests.support.storage import rejected, rows

pytestmark = pytest.mark.memory


def make_service(tmp_path):
    config = Config(
        vault=tmp_path / "vault", llm=LLMConfig(), retrieval=RetrievalConfig(method="keyword")
    )
    service = MemoryService(config)
    service.initialize_files()
    return service


def import_extractor(*candidates):
    return StaticExtractor(ExtractionResult(memories=list(candidates)))


def draft(text, topic="misc", **context):
    return MemoryDraft(
        text=text, topic=topic, context=MemoryContext(**context) if context else None
    )


def message_source(service, content):
    sessions = SessionStore(service.paths)
    session = sessions.create()
    sessions.append(
        session, {"type": "message", "role": "user", "id": "m-test", "content": content}
    )
    return {"session_id": session.id, "message_id": "m-test"}


@pytest.mark.parametrize("question", [None, "是在哪个展馆？"])
def test_context_and_trusted_source_survive_import_and_approval(tmp_path, question):
    context = MemoryContext(event_time="2024-06", emotion={"event": "紧张", "recollection": "开心"})
    candidate = Candidate(text="参观展览", topic="events", context=context, question=question)
    svc = make_service(tmp_path)
    extractor = import_extractor(candidate)
    original = "2024年6月参加展览时紧张，现在想起来开心。"
    source = message_source(svc, original)
    version, candidates = svc.prepare_import(original, extractor=extractor)
    result = svc.apply_import(candidates, version, **source)
    if question:
        (queued,) = result.queued
        assert svc.pending() == [queued]
        assert queued.context == context and not result.admitted
        entry = svc.approve(queued.id)
    else:
        (entry,) = result.admitted
        assert result.to_dict()["admitted"][0]["context"]["emotion"] == context.emotion.model_dump(
            exclude_none=True
        )
    assert svc.store.find(entry.id).context == context
    assert (
        entry.source_session_id == source["session_id"]
        and entry.source_message_id == source["message_id"]
    )
    assert svc.read_memory_source(entry.id)["message"]["content"] == original
    assert svc.memory_referencing_session(source["session_id"]) == entry.id


def test_import_dry_run_and_duplicate_retry(tmp_path):
    svc = make_service(tmp_path)
    extractor = import_extractor(
        Candidate(
            text="有过紧张的感受",
            topic="events",
            context=MemoryContext(emotion={"event": "紧张"}),
        ),
        Candidate(text="也许在附近", topic="location", question="具体在哪里？"),
    )
    result = svc.import_text("外部材料", dry_run=True, extractor=extractor)
    assert result.to_dict()["admitted"][0]["context"] == {"emotion": {"event": "紧张"}}
    assert [p.text for p in result.queued] == ["也许在附近"]
    assert not svc.pending() and not svc.current_facts() and not rows(svc.paths, "audit")
    saved = svc.import_text("外部材料", extractor=extractor)
    again = svc.import_text("外部材料", extractor=extractor)
    assert again.duplicates == ["有过紧张的感受"] and not again.admitted
    assert again.queued == saved.queued and len(svc.pending()) == 1
    assert [event["action"] for event in rows(svc.paths, "audit")] == ["add"]


def test_import_rejects_stale_evidence_across_call_and_retries_fresh(tmp_path):
    svc = make_service(tmp_path)
    extractor = import_extractor(Candidate(text="导入的事实", topic="misc"))
    stale, candidates = svc.prepare_import("材料", extractor=extractor)
    svc.note("读取后发生了另一次写入")
    with pytest.raises(ValueError, match="fresh evidence"):
        svc.apply_import(candidates, stale)
    assert [r.text for r in svc.current_facts()] == ["读取后发生了另一次写入"]
    assert svc.import_text("材料", extractor=extractor).admitted[0].text == "导入的事实"


def test_source_identity_is_idempotent_without_sharing_unrelated_messages(tmp_path):
    svc = make_service(tmp_path)
    text = "合成候选"
    one, two = message_source(svc, text), message_source(svc, text)
    record = draft(text)
    pending = svc.create_pending(record, "需要确认吗？", [], **one)
    assert svc.create_pending(record, "需要确认吗？", [], **one).id == pending.id
    other = svc.create_pending(record, "需要确认吗？", [], **two)
    assert other.id != pending.id and svc.queue.deletion_preview(two["session_id"])[0] == [other]
    with pytest.raises(ValueError):
        svc.create_pending(
            record, "需要确认吗？", [], session_id=one["session_id"], message_id="missing"
        )
    entry = svc.add(record, entry_id="mem-fixed", **one)
    assert svc.add(record, entry_id="mem-fixed", **one) == entry
    with pytest.raises(ValueError):
        svc.add(record, entry_id="mem-fixed", **two)
    assert svc.store.entries() == [entry]
    generated = svc.add(draft("另一条事实", "general/misc"), **one)
    reopened = MemoryService(svc.config)
    assert reopened.add(draft("另一条事实", "misc"), **one).id == generated.id
    independent = reopened.add(draft("另一条事实", "misc"), **two)
    assert independent.id != generated.id
    assert [event["action"] for event in rows(reopened.paths, "audit")] == ["add"] * 3


def test_queue_question_and_payload_cannot_store_credentials(tmp_path):
    svc = make_service(tmp_path)
    secret = "api_key=synthetic-token-123"
    with pytest.raises(ValueError):
        svc.create_pending(draft("普通事实"), secret, [])
    with pytest.raises(ValueError):
        svc.create_pending(draft("普通事实", location=secret), "何时？", [])
    assert not svc.pending() and not svc.store.entries()


def test_init_creates_vault_database(tmp_path):
    service = make_service(tmp_path)
    initialize_vault(service.paths, service.initialize_files)
    vault = tmp_path / "vault"
    assert (vault / "syvrio.sqlite3").is_file()


def test_undo_rejection_restores_original_candidate(tmp_path):
    from syvrio.backend.modules.memory import TurnJournal

    service = make_service(tmp_path)
    session = SessionStore(service.paths).create()
    candidate = service.create_pending(draft("Synthetic candidate"), "Which?", [])
    journal = TurnJournal(service.paths, session.id, "t-1")
    with journal.capture():
        service.reject(candidate.id)
    assert rejected(service.queue) == [candidate]
    journal.restore()
    assert service.pending() == [candidate] and not rejected(service.queue)


@pytest.mark.parametrize("override", [None, "我喜欢深烘咖啡"])
def test_approval_retries_and_never_changes_related_fact(tmp_path, override):
    svc = make_service(tmp_path)
    old = svc.note("我喜欢喝茶", "preferences")
    item = svc.create_pending(
        draft("我喜欢咖啡", topic="preferences", event_time="2024"), "这是新增偏好吗？", [old.id]
    )
    order = svc.approve(item.id, text_override=override)
    assert order.text == (override or item.text) and order.id != old.id
    assert order.context == (None if override else item.context)
    assert svc.store.find(old.id).status == "active" and svc.store.find(old.id).text == old.text
    assert not svc.pending() and not rejected(svc.queue)
    before = rows(svc.paths, "audit")
    assert svc.approve(item.id, text_override=override) == order
    with pytest.raises(ValueError):
        svc.approve(item.id, text_override="不同的重试正文")
    assert rows(svc.paths, "audit") == before
    assert [line["action"] for line in before] == ["add", "add"]


def test_review_keeps_deprecated_related_fact_and_archive_contains_original_only(tmp_path):
    svc = make_service(tmp_path)
    old = svc.note("先前事实")
    item = svc.create_pending(draft("待确认", location="示例展厅"), "这里指哪里？", [old.id])
    svc.deprecate(old.id)
    before = rows(svc.paths, "audit")
    assert svc.reject(item.id) == item
    assert rejected(svc.queue) == [item]
    assert not svc.pending() and svc.store.find(old.id).status == "deprecated"
    assert rows(svc.paths, "audit") == before


@pytest.mark.parametrize("value", ["", "   ", "API key: demo-placeholder"])
def test_invalid_approval_keeps_original_and_all_files(tmp_path, value):
    svc = make_service(tmp_path)
    item = svc.create_pending(draft("候选"), "是这个意思吗？", [])
    before = svc.pending()
    with pytest.raises(ValueError):
        svc.approve(item.id, text_override=value)
    assert svc.pending() == [item] and svc.pending() == before
    assert not svc.current_facts() and not rows(svc.paths, "audit")


def test_recall_and_read_topic_return_structured_active_facts(tmp_path):
    service = make_service(tmp_path)
    wanted = service.note("喜欢清淡风味", topic="preferences")
    old = service.note("以前的偏好", topic="preferences")
    service.deprecate(old.id)
    (hit,) = service.recall("清淡")
    assert hit.id == wanted.id and hit.topic == "general/preferences"
    result = service.read_topic("general/preferences")
    assert result == {
        "topic": "general/preferences",
        "title": "preferences",
        "entries": [hit.model_dump(exclude_none=True)],
    }
    assert set(result["entries"][0]) == {"id", "status", "text", "topic", "revision"}
    assert hit.revision == wanted.revision
    topics = service.topics()
    assert len(topics) == 1 and topics[0]["entries"] == 1
    with pytest.raises((ValueError, KeyError)):
        service.read_topic("../preferences")
    with pytest.raises(KeyError):
        service.read_topic("no-such-topic")


@pytest.mark.parametrize("filtered", [False, True], ids=["exact-field", "location-filter"])
def test_recall_decodes_matched_context_once(tmp_path, filtered):
    from unittest.mock import patch

    service = make_service(tmp_path)
    fact = service.store.append("events", "口味：清淡", context=MemoryContext(location="展馆"))
    service.store.snapshot()
    with patch.object(
        MemoryContext, "model_validate_json", wraps=MemoryContext.model_validate_json
    ) as decode:
        if filtered:
            (hit,) = service.recall("清淡", location="展馆")
        else:
            hit = service.current_field("口味")
        assert hit.id == fact.id
        assert decode.call_count == 1
    hit.context.location = "其他地点"
    assert service.current_field("口味").context.location == "展馆"


def test_load_persona_missing_or_empty(tmp_path):
    from syvrio.backend.modules.memory import load_persona, save_soul_document

    vault = tmp_path / "vault"
    vault.mkdir()
    assert load_persona(vault) == ""
    save_soul_document(vault, "   \n")
    assert load_persona(vault) == ""


@pytest.mark.parametrize(
    "text",
    [
        "api_key demo-123456",
        "password=!Demo1234",
        "验证码 458712请勿转发",
        "密码是 合成测试口令",
        "我的 API 密钥是 synthetic-token-1234",
    ],
)
def test_note_correct_and_import_reject_secrets(tmp_path, text):
    svc = make_service(tmp_path)
    extractor = import_extractor(Candidate(text=text, topic="misc"))
    with pytest.raises(ValueError):
        svc.note(text)
    entry = svc.note("普通偏好", "preferences")
    with pytest.raises(ValueError):
        svc.correct(entry.id, draft(text))
    result = svc.import_text("合成材料", extractor=extractor)
    assert result.blocked and text not in repr(result.blocked)
    assert not result.admitted and not result.queued and svc.current_facts() == [entry]


def test_normal_credential_description_can_be_imported(tmp_path):
    text = "这个软件的密码管理器好用"
    svc = make_service(tmp_path)
    extractor = import_extractor(Candidate(text=text, topic="devices"))
    assert svc.import_text(text, extractor=extractor).admitted[0].text == text


def test_approve_rejects_secret_from_manually_edited_candidate(tmp_path):
    svc = make_service(tmp_path)
    item = PendingItem(text="api_key=abcd1234", topic="misc", question="确认吗？")
    svc.queue.add(item)
    with pytest.raises(ValueError):
        svc.approve(item.id)
    assert svc.pending() == [item] and not svc.current_facts()


@pytest.mark.parametrize(
    ("operation", "stage"),
    [
        ("approve", "audit"),
        ("approve", "resolve"),
        ("approve", "context_job"),
        ("correct", "version"),
        ("correct", "audit"),
        ("transition", "status"),
        ("reject", "pending"),
        ("deprecate", "audit"),
    ],
)
def test_failed_multi_file_operations_restore_every_file_and_can_retry(
    tmp_path, monkeypatch, operation, stage
):
    from syvrio.backend.modules.memory.service import core as service_module

    svc = make_service(tmp_path)
    old = svc.note("最初事实", "old")
    pending = svc.create_pending(draft("待确认的事实", "new"), "具体是什么？", [old.id])

    def snapshot():
        return {
            name: rows(svc.paths, name)
            for name in (
                "memories",
                "topics",
                "candidates",
                "candidate_related",
                "audit",
                "jobs",
            )
        }

    def execute():
        if operation == "approve":
            return svc.approve(pending.id, text_override="实际确认的事实")
        if operation == "correct":
            return svc.correct(old.id, draft("更正文", "new"))
        if operation == "transition":
            return svc.transition(old.id, draft("后续事实", "new"), previous_valid_to="2025")
        if operation == "reject":
            return svc.reject(pending.id)
        return svc.deprecate(old.id)

    def fail(*args, **kwargs):
        raise OSError("injected disk error")

    before = snapshot()
    with monkeypatch.context() as patch:
        if stage == "audit":
            with transaction(svc.paths) as db:
                db.execute(
                    "CREATE TRIGGER inject BEFORE INSERT ON audit BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END"
                )
        elif stage == "version":
            with transaction(svc.paths) as db:
                db.execute(
                    "CREATE TRIGGER inject BEFORE INSERT ON memory_versions BEGIN SELECT RAISE(ABORT, 'injected history failure'); END"
                )
        elif stage == "pending":
            with transaction(svc.paths) as db:
                db.execute(
                    "CREATE TRIGGER inject BEFORE UPDATE ON candidates BEGIN SELECT RAISE(ABORT, 'injected disk error'); END"
                )
        else:
            obj, name = {
                "status": (svc.store, "save_revision"),
                "resolve": (svc.queue, "resolve"),
                "context_job": (service_module, "enqueue_context_fill"),
            }[stage]
            patch.setattr(obj, name, fail)
        with pytest.raises((OSError, sqlite3.IntegrityError), match="injected"):
            execute()
    with transaction(svc.paths) as db:
        db.execute("DROP TRIGGER IF EXISTS inject")
    assert snapshot() == before
    assert svc.store.find(old.id).status == "active" and svc.pending() == [pending]
    execute()
    assert snapshot() != before
    if operation in {"approve", "reject"}:
        assert not svc.pending() and svc.store.find(old.id).status == "active"
    elif operation == "transition":
        assert (
            svc.store.find(old.id).status == "active"
            and svc.store.find(old.id).context.valid_to == "2025"
        )
    elif operation == "correct":
        assert svc.store.find(old.id).text == "更正文" and svc.pending() == [pending]
    else:
        assert svc.store.find(old.id).status == "deprecated" and svc.pending() == [pending]


def test_context_edit_keeps_source_and_manual_deprecate_checks_revision(tmp_path):
    from syvrio.backend.modules.memory.service.core import MemoryRevisionConflict

    svc = make_service(tmp_path)
    source = message_source(svc, "2026年1月在展厅参加活动。")
    entry = svc.memorize(draft("参加活动", "events", location="旧地点"), **source)

    edited = svc.correct(
        entry.id,
        MemoryCorrection(context={"location": "新地点"}, expected_revision=entry.revision),
        preserve_source=True,
    )
    assert edited.context.location == "新地点"
    assert (edited.source_session_id, edited.source_message_id) == (
        source["session_id"],
        source["message_id"],
    )
    with pytest.raises(MemoryRevisionConflict):
        svc.deprecate(entry.id, expected_revision=entry.revision)
    assert svc.deprecate(entry.id, expected_revision=edited.revision).status == "deprecated"


def test_search_memories_matches_context_text_and_respects_topic(tmp_path):
    svc = make_service(tmp_path)
    use_cases = MemoryUseCases(svc)
    travel = svc.memorize(draft("周末去看了荷花", topic="travel", location="杭州西湖"))
    work = svc.memorize(draft("周末在杭州开会", topic="work", location="杭州"))

    # 正文不含「杭州」，由 context（地点）的字面兜底命中；主题过滤只保留 travel。
    scoped = use_cases.search_memories("杭州", topic="travel")
    assert [hit["id"] for hit in scoped["hits"]] == [travel.id]
    assert scoped["hits"][0]["context"] == {"location": "杭州西湖"}

    # 不过滤主题时两条都命中：work 来自正文，travel 来自 context。
    every = use_cases.search_memories("杭州")
    assert {hit["id"] for hit in every["hits"]} == {travel.id, work.id}


def test_search_memories_widens_candidates_for_topic_filters(tmp_path):
    svc = make_service(tmp_path)
    use_cases = MemoryUseCases(svc)
    svc.note("记录甲", "notes")
    svc.note("记录乙", "notes")
    limits: list[int] = []

    class SpyRetriever:
        def search(self, query, limit=10, *, snapshot=None):
            limits.append(limit)
            return original.search(query, limit, snapshot=snapshot)

    original = svc.retriever
    svc.retriever = SpyRetriever()
    try:
        use_cases.search_memories("记录", topic="notes")
        use_cases.search_memories("记录")
    finally:
        svc.retriever = original
    assert limits == [200, 20]
