from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.modules.memory import MemoryContext, MemoryUpdate
from syvrio.backend.modules.memory.repo.store import MemoryStore

pytestmark = pytest.mark.memory


def test_context_tag_roundtrip_and_status_change_preserve_id(tmp_path):
    store = MemoryStore(tmp_path)
    context = MemoryContext(
        event_time="2024-06",
        location="合成`展馆\n入口",
        emotion={"event": "有点紧张", "recollection": "挺\n开心"},
    )
    entry = store.append(
        "events", "参加合成展览", context=context, when=datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert store.find(entry.id).context == context
    assert entry.timestamp == "2026-01-01T00:00:00+00:00"
    assert store.set_status(entry.id, "deprecated")
    loaded = store.find(entry.id)
    assert loaded.id == entry.id and loaded.context == context
    assert loaded.text == "参加合成展览"


def test_cached_snapshot_tracks_topic_visibility_and_does_not_share_mutable_context(tmp_path):
    store = MemoryStore(tmp_path)
    entry = store.append("topic", "synthetic", context=MemoryContext(location="原地点"))
    snapshot = store.snapshot()
    assert store.snapshot() is snapshot
    snapshot.by_id[entry.id].context.location = "未保存"
    assert store.snapshot().by_id[entry.id].context.location == "原地点"
    with transaction(store.paths) as db:
        db.execute("UPDATE topics SET archived=1 WHERE name=?", (entry.topic,))
    assert store.snapshot().records == ()
    with transaction(store.paths) as db:
        db.execute("UPDATE topics SET archived=0 WHERE name=?", (entry.topic,))
    assert store.snapshot().records == snapshot.records


@pytest.mark.parametrize(
    "source", ["import:合成`笔记.md", "合成\n来源\r尾行", "~syvrio-escaped~literal%20"]
)
def test_metadata_special_characters_roundtrip_with_stable_id(tmp_path, source):
    store = MemoryStore(tmp_path)
    entry = store.append("test", "合成正文 `status=deleted`", extra={"custom.note": source})
    assert store.entries() == [entry]
    assert store.set_status(entry.id, "deprecated")
    loaded = store.find(entry.id)
    assert loaded is not None and loaded.status == "deprecated"
    assert loaded.metadata["custom.note"] == source
    assert loaded.text == entry.text
    assert len(store.entries(include_inactive=True)) == 1


def test_metadata_literal_percent_sequences_remain_unchanged(tmp_path):
    store = MemoryStore(tmp_path)
    entry = store.append("test", "合成正文", extra={"custom.origin": "import:synthetic%60file.md"})
    assert store.entries() == [entry]


def test_append_retries_duplicate_entry_id(tmp_path, monkeypatch):
    from syvrio.backend.modules.memory.repo import store as store_module

    store = MemoryStore(tmp_path)
    stamp = datetime(2026, 10, 24, 12, 53, 48, tzinfo=UTC)
    tokens = iter(["175a", "175a", "beef"])
    monkeypatch.setattr(store_module.secrets, "token_hex", lambda _: next(tokens))

    first = store.append("a", "第一条", when=stamp)
    second = store.append("b", "第二条", when=stamp)

    assert first.id.endswith("175a")
    assert second.id.endswith("beef")
    assert len({entry.id for entry in store.entries()}) == 2


def test_trailing_tag_like_text_is_not_metadata(tmp_path):
    store = MemoryStore(tmp_path)
    entry = store.append("misc", "临时记录 `status=deleted`")

    loaded = store.entries()[0]
    assert loaded.status == "active"
    assert loaded.text == "临时记录 `status=deleted`"
    assert loaded.id == entry.id


def test_trailing_fake_id_does_not_replace_entry_id(tmp_path):
    store = MemoryStore(tmp_path)
    entry = store.append("misc", "记录 `id=mem-fake`")

    loaded = store.entries()[0]
    assert loaded.id == entry.id
    assert loaded.text == "记录 `id=mem-fake`"


def test_naive_recorded_at_rejected(tmp_path):
    with pytest.raises(ValueError):
        MemoryStore(tmp_path).append("synthetic", "fact", when=datetime(2020, 1, 1))


def test_only_actual_changes_log_new_values_and_keep_unmanaged_extensions(tmp_path):
    store = MemoryStore(tmp_path)
    entry = store.append(
        "personal/exhibit", "参展", context=MemoryContext(emotion={"event": "紧张"})
    )
    context = MemoryContext(emotion={"event": "紧张", "recollection": "开心"}, location="示例展厅")
    update = MemoryUpdate(id=entry.id, context=context, status="deprecated")
    store.save_revision(entry.id, update)
    original = store.find(entry.id)
    store.save_revision(entry.id, update)
    assert store.find(entry.id) == original
    with pytest.raises(ValueError, match="already has a value"):
        store.fill_context(entry.id, MemoryContext(emotion={"event": "平静"}))
    assert store.find(entry.id) == original
    with transaction(store.paths, write=False) as db:
        history = [
            {"id": json.loads(details)["memory_id"], "change": json.loads(change)}
            for details, change in db.execute(
                "SELECT details,memory_change FROM audit ORDER BY seq"
            )
        ]
    assert history == [
        {"id": entry.id, "change": "created"},
        {
            "id": entry.id,
            "change": {
                "status": "deprecated",
                "context": {"emotion": {"recollection": "开心"}, "location": "示例展厅"},
            },
        },
    ]


def test_fill_range_validated_against_existing_partial_date(tmp_path):
    store = MemoryStore(tmp_path)
    entry = store.append("events", "参加会议", context=MemoryContext(valid_from="2025"))
    with pytest.raises(ValueError):
        store.fill_context(entry.id, MemoryContext(valid_to="2024"))
    assert store.find(entry.id).context.valid_to is None
    with transaction(store.paths, write=False) as db:
        assert db.execute("SELECT count(*) FROM audit").fetchone()[0] == 1


@pytest.mark.parametrize(
    "body", [" \tfirst\n\n~~~~\r\n* name\n", "中文\r    indent\r\n尾部 \n\n", "\n第一行\n最后 "]
)
def test_multiline_memory_text_preserves_whitespace_and_line_endings(tmp_path, body):
    store = MemoryStore(tmp_path)
    entry = store.append("personal/events", body)
    assert entry.text == store.find(entry.id).text == body
