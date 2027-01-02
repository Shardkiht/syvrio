from __future__ import annotations

from datetime import date

import pytest

from syvrio.backend.modules.memory import (
    MemoryContext,
    MemoryDraft,
    resolve_relative,
)
from tests.support.storage import rows

pytestmark = pytest.mark.memory


def test_inference_review_edit_and_source_changes_preserve_history(service):
    source = service.note("偏好阅读")
    item = service.propose_inference("可能喜欢安静活动", [source.id], "爱好")
    confirmed = service.review_inference(item.id, "confirm")
    assert confirmed.status == "confirmed"
    initial = rows(service.paths, "inferences")
    assert (
        service.review_inference(item.id, "confirm") == confirmed
        and rows(service.paths, "inferences") == initial
    )
    replacement = service.review_inference(item.id, "correct", "可能喜欢室内活动")
    assert replacement.id != item.id and replacement.status == "confirmed"
    assert replacement.kind == item.kind and replacement.source_ids == [source.id]
    history = {i.id: i for i in service.list_inferences()}
    assert history[item.id].status == "deprecated" and history[item.id].text == item.text
    assert history[replacement.id] == replacement
    assert service.store.entries() == [source]
    before = rows(service.paths, "inferences")
    service.correct(source.id, MemoryDraft(text="只喜欢阅读散文", topic="preferences"))
    service.list_inferences()
    assert rows(service.paths, "inferences") == before


def test_deprecated_inference_stays_deprecated_until_a_new_record(service):
    source = service.note("合成事实")
    item = service.propose_inference("合成假设", [source.id], "主题")
    service.review_inference(item.id, "reject")
    assert service.review_inference(item.id, "reject").status == "deprecated"
    assert service.propose_inference(item.text, item.source_ids, item.kind).id == item.id
    with pytest.raises(ValueError):
        service.review_inference(item.id, "confirm")


def test_unknown_source_or_inference_source_is_rejected(service):
    fact = service.note("合成事实")
    item = service.propose_inference("合成假设", [fact.id], "动态主题")
    for key in ("missing", item.id):
        with pytest.raises(ValueError):
            service.propose_inference("缺少事实来源", [key], "动态主题")
    assert service.list_inferences() == [item]


def test_source_retains_original_time_zone_and_distinct_event_date(service):
    from syvrio.backend.modules.sessions.repo.store import SessionStore

    store = SessionStore(service.paths)
    session = store.create()
    at = "2024-03-01T00:10:00+08:00"
    store.append(
        session,
        {
            "type": "message",
            "role": "user",
            "id": "source",
            "at": at,
            "content": "昨天参加展览，当时紧张，现在回想很开心",
        },
    )
    resolved = resolve_relative("昨天", at)
    record = MemoryDraft(
        text="参加展览",
        topic="events",
        context=MemoryContext(
            event_time=resolved, emotion={"event": "紧张", "recollection": "开心"}
        ),
    )
    entry = service.memorize(record, session_id=session.id, message_id="source")
    assert entry.context.event_time == "2024-02-29"
    original = service.read_memory_source(entry.id)["message"]
    assert original["at"] == "2024-02-29T16:10:00+00:00"
    pending = store.first_pending(session.id)
    assert pending["at"] == original["at"]
    assert pending["original_local_date"] == original["original_local_date"]
    local_day = date.fromisoformat(original["original_local_date"])
    assert resolve_relative("昨天", local_day) == resolved
    assert {"event": "紧张", "recollection": "开心"} == entry.context.emotion.model_dump(
        exclude_none=True
    )


def test_filtered_recall_filters_before_limit(service):
    from syvrio.backend.modules.memory import SearchHit

    first = service.note("合成展览旧记录")
    second = service.add(
        MemoryDraft(
            text="合成展览新记录", topic="events", context=MemoryContext(event_time="2024-06")
        )
    )

    class Ranked:
        def search(self, query, limit=10, *, snapshot=None):
            return [SearchHit(id=e.id, text=e.text, topic=e.topic) for e in (first, second)][:limit]

    service.retriever = Ranked()
    assert [h.id for h in service.recall("展览", 1, time_range={"start": "2024"})] == [second.id]
    assert [h.id for h in service.recall("展览", 1)] == [first.id]


def test_keyword_context_retrieval_keeps_old_memories_without_filters(service):
    from datetime import UTC, datetime

    old = service.store.append("events", "合成展览旧记录", when=datetime(2024, 6, 1, tzinfo=UTC))
    wanted = service.store.append(
        "events",
        "合成展览新记录",
        context=MemoryContext(
            event_time="2024-06",
            location="合成展馆",
            emotion={"event": "满怀期待", "recollection": "释然"},
        ),
    )
    service.store.append("events", "合成展览另一记录", context=MemoryContext(event_time="2025"))
    hits = service.recall(
        "合成展览", time_range={"start": "2024", "end": "2024"}, location="展馆", emotion="期待"
    )
    assert [hit.id for hit in hits] == [wanted.id]
    assert hits[0].model_dump(exclude_none=True, warnings="error")["context"]["emotion"] == {
        "event": "满怀期待",
        "recollection": "释然",
    }
    assert [hit.id for hit in service.recall("合成展览", emotion="释然")] == [wanted.id]
    assert not service.recall("合成展览", emotion="待释")
    assert old.id in {hit.id for hit in service.recall("合成展览")}
    assert old.id not in {
        hit.id for hit in service.recall("合成展览", time_range={"start": "2024", "end": "2024"})
    }


@pytest.mark.parametrize("action", ["deprecate", "correct", "transition"])
def test_formal_mutations_require_no_inference_review_and_keep_audit(service, monkeypatch, action):
    source = service.note("合成事实", "work")
    item = service.propose_inference("合成假设", [source.id], "工作")
    confirmed = service.review_inference(item.id, "confirm")
    original = rows(service.paths, "inferences")

    def fail(*args):
        pytest.fail("A formal fact change must not mutate inferences.")

    monkeypatch.setattr(service.inferences, "record", fail)
    if action == "deprecate":
        service.deprecate(source.id)
    elif action == "correct":
        corrected = service.correct(source.id, MemoryDraft(text="更正事实", topic="work"))
        assert corrected.id == source.id and corrected.revision > source.revision
    else:
        new = service.transition(
            source.id, MemoryDraft(text="新的事实", topic="work"), previous_valid_to="2026-10"
        )
        assert (
            new.supersedes == source.id
            and service.store.find(source.id).context.valid_to == "2026-10"
        )
    assert (
        service.list_inferences() == [confirmed] and rows(service.paths, "inferences") == original
    )
    audit = rows(service.paths, "audit")
    assert audit[0]["action"] == "add"
    assert audit[-1]["action"] == ("correct" if action == "correct" else "update")


@pytest.mark.parametrize("known_end", [True, False])
def test_transition_keeps_history_and_does_not_invent_dates(service, known_end):
    old = service.note("住在 A", "home")
    new = service.transition(
        old.id,
        MemoryDraft(text="搬到了 B", topic="home"),
        previous_valid_to="2025" if known_end else None,
    )
    recovered = service.store.find(old.id)
    assert recovered.status == "active" and recovered.text == old.text
    assert recovered.context == (MemoryContext(valid_to="2025") if known_end else None)
    assert new.context is None and new.supersedes == old.id
