from __future__ import annotations

import sqlite3

import pytest

from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.modules.memory import MemoryDraft, PendingItem
from syvrio.backend.modules.memory.repo.queue import PendingQueue
from tests.support.storage import rejected

pytestmark = pytest.mark.memory


def make_item(item_id: str = "p-1") -> PendingItem:
    return PendingItem(
        id=item_id,
        created_at="2026-10-22T12:00:00+00:00",
        text="候选事实",
        topic="preferences",
        question="请问具体是哪一天？",
    )


def test_add_and_load(tmp_path):
    queue = PendingQueue(tmp_path)
    queue.add(make_item())
    assert [item.id for item in queue.all()] == ["p-1"]
    assert queue.get("p-1").text == "候选事实"


@pytest.mark.parametrize("failed", [False, True])
def test_archived_deletion_commits_or_restores_pending(tmp_path, failed, monkeypatch):

    from syvrio.backend.modules.sessions.repo.store import SessionStore

    sessions = SessionStore(tmp_path)
    session = sessions.create()
    sessions.set_archived(session.id, True)
    queue = PendingQueue(tmp_path)
    queue.add(make_item().model_copy(update={"session_id": session.id, "message_id": "m-1"}))
    queue.add(make_item("other"))
    original = queue.all()
    _, revision = queue.deletion_preview(session.id)

    def delete():
        return sessions.delete(
            session.id,
            archived=True,
            before_delete=lambda: queue.remove_for_session(session.id, revision),
        )

    assert original == [] or [item.id for item in original] == ["other"]
    if failed:
        with transaction(sessions.paths) as db:
            db.execute(
                "CREATE TRIGGER fail_delete BEFORE DELETE ON sessions BEGIN SELECT RAISE(ABORT,'fault'); END"
            )
        with pytest.raises(sqlite3.IntegrityError):
            delete()
        assert sessions.exists(session.id, archived=True)
        assert queue.get("p-1") is not None
        assert queue.get("p-1", active_only=True) is None
        assert queue.all() == original
    else:
        assert delete()
        assert not sessions.exists(session.id, archived=True)
        assert queue.get("p-1") is None
    assert [item.id for item in PendingQueue(tmp_path).all()] == ["other"]


def test_resolve_removes_and_logs(tmp_path):
    queue = PendingQueue(tmp_path)
    queue.add(make_item())
    queue.add(make_item("p-2"))

    resolved = queue.resolve("p-1", "approved")

    assert resolved.id == "p-1"
    assert [item.id for item in queue.all()] == ["p-2"]
    assert not rejected(queue)


def test_rejection_preserves_candidate_fields(tmp_path):
    queue = PendingQueue(tmp_path)
    row = make_item()
    queue.add(row)
    queue.resolve(row.id, "rejected")
    assert not queue.all() and rejected(queue) == [row]


def test_resolve_missing_returns_none(tmp_path):
    assert PendingQueue(tmp_path).resolve("nope", "rejected") is None


def test_duplicate_add_is_idempotent_and_conflict_is_rejected(tmp_path):
    queue = PendingQueue(tmp_path)
    original = make_item("p-dup")
    queue.add(original)
    queue.add(original)
    with pytest.raises(ValueError, match="Duplicate"):
        queue.add(original.model_copy(update={"text": "changed"}))
    assert queue.all() == [original]


def test_failed_rejection_is_retryable(tmp_path):
    queue = PendingQueue(tmp_path)
    row = make_item()
    queue.add(row)
    with transaction(queue.paths) as db:
        db.execute(
            "CREATE TRIGGER inject AFTER UPDATE ON candidates BEGIN SELECT RAISE(ABORT,'fault'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        queue.resolve(row.id, "rejected")
    assert queue.all() == [row] and not rejected(queue)
    with transaction(queue.paths) as db:
        db.execute("DROP TRIGGER inject")
    queue.resolve(row.id, "rejected")
    assert not queue.all() and rejected(queue) == [row]


def test_process_interruption_preserves_session_and_related_candidate(tmp_path):
    import subprocess
    import sys

    from syvrio.backend.modules.sessions.repo.store import SessionStore

    sessions = SessionStore(tmp_path)
    session = sessions.create()
    sessions.append(
        session, {"type": "message", "role": "user", "id": "m1", "content": "synthetic"}
    )
    queue = PendingQueue(sessions.paths)
    row = make_item().model_copy(update={"session_id": session.id, "message_id": "m1"})
    queue.add(row)
    sessions.set_archived(session.id, True)
    code = """import os,sys
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.modules.sessions.repo.store import SessionStore
from pathlib import Path
s=SessionStore(Path(sys.argv[1]))
with transaction(s.paths) as db:
    db.execute("delete from candidates")
    db.execute("delete from sessions")
    os._exit(42)
"""
    assert subprocess.run([sys.executable, "-c", code, str(tmp_path)]).returncode == 42
    assert sessions.load(session.id, archived=True).user_texts() == ["synthetic"]
    assert queue.get(row.id) is not None
    assert queue.get(row.id, active_only=True) is None


def test_duplicate_only_reads_matching_candidates(tmp_path):
    queue = PendingQueue(tmp_path)
    for index in range(12):
        queue.add(make_item(str(index)).model_copy(update={"text": f"item {index}"}))
    statements = []
    with transaction(queue.paths) as db:
        db.set_trace_callback(statements.append)
        result = queue.add_unique(make_item("other").model_copy(update={"text": "item 11"}))
    assert result.id == "11"
    assert sum(sql.startswith("SELECT memory_id FROM candidate_related") for sql in statements) == 1


def test_bulk_list_and_delete_revision_only_read_required_rows(tmp_path):
    queue = PendingQueue(tmp_path)
    for i in range(20):
        row = make_item(f"p-{i:02}").model_copy(
            update={
                "session_id": "s-test",
                "message_id": "m-test",
                "related_ids": ["mem-b", "mem-a"],
            }
        )
        queue.add(row)
    statements = []
    with transaction(queue.paths) as db:
        db.set_trace_callback(statements.append)

        def selects():
            return [sql for sql in statements if sql.lstrip().startswith("SELECT")]

        items = queue.all()
        assert len(selects()) == 2 and len(items) == 20
        assert all(item.related_ids == ["mem-b", "mem-a"] for item in items)
        statements.clear()
        preview, revision = queue.deletion_preview("s-test")
        assert preview == items and len(selects()) == 2
        statements.clear()
        queue.remove_for_session("s-test", revision)
        assert len(selects()) == 1 and "SELECT id,revision" in selects()[0]


@pytest.mark.parametrize("change", ["add", "edit", "remove"])
def test_delete_rechecks_revision_in_write_transaction(tmp_path, change):
    from syvrio.backend.infra.persistence.errors import SessionDeletionChanged

    queue = PendingQueue(tmp_path)
    item = make_item().model_copy(update={"session_id": "s-test", "message_id": "m-test"})
    queue.add(item)
    _, revision = queue.deletion_preview("s-test")
    if change == "add":
        queue.add(item.model_copy(update={"id": "p-other"}))
    elif change == "edit":
        with transaction(queue.paths) as db:
            db.execute(
                "UPDATE candidates SET text='edited',revision=revision+1 WHERE id=?", (item.id,)
            )
    else:
        queue.resolve(item.id, "rejected")
    before = queue.all()
    with pytest.raises(SessionDeletionChanged):
        queue.remove_for_session("s-test", revision)
    assert queue.all() == before


def test_candidate_related_cascades_on_approve_and_session_removal(service):
    from syvrio.backend.modules.sessions.repo.store import SessionStore

    source = service.note("来源事实")
    approved = service.create_pending(
        MemoryDraft(text="批准候选", topic="preferences"), "确认加入？", [source.id]
    )
    service.approve(approved.id)
    with transaction(service.paths, write=False) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM candidate_related WHERE candidate_id=?", (approved.id,)
            ).fetchone()[0]
            == 0
        )

    sessions = SessionStore(service.paths)
    session = sessions.create()
    sessions.append(
        session, {"type": "message", "role": "user", "id": "m-1", "content": "synthetic"}
    )
    pending = service.create_pending(
        MemoryDraft(text="批量候选", topic="preferences"),
        "确认加入？",
        [source.id],
        session_id=session.id,
        message_id="m-1",
    )
    _, revision = service.queue.deletion_preview(session.id)
    service.queue.remove_for_session(session.id, revision)
    with transaction(service.paths, write=False) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM candidate_related WHERE candidate_id=?", (pending.id,)
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute("SELECT count(*) FROM candidates WHERE id=?", (pending.id,)).fetchone()[0]
            == 0
        )


def test_archived_session_candidates_hidden_from_queue_until_unarchived(tmp_path):
    from syvrio.backend.modules.memory.repo.store import MemoryStore
    from syvrio.backend.modules.sessions.repo.store import SessionStore

    sessions = SessionStore(tmp_path)
    session = sessions.create()
    queue = PendingQueue(tmp_path)
    archived = make_item("p-archived").model_copy(
        update={"session_id": session.id, "message_id": "m-1", "topic": "archived-topic"}
    )
    queue.add(archived)
    queue.add(make_item("other"))
    sessions.set_archived(session.id, True)

    assert [item.id for item in queue.all()] == ["other"]
    assert queue.count() == 1
    assert MemoryStore(tmp_path).counts()["pending"] == 1
    page = queue.browse_page()
    assert [item["id"] for item in page["items"]] == ["other"]
    assert page["topics"] == ["preferences"]
    assert queue.get("p-archived") is not None
    assert queue.get("p-archived", active_only=True) is None

    sessions.set_archived(session.id, False)
    assert {item.id for item in queue.all()} == {"p-archived", "other"}
    assert queue.count() == 2
    assert MemoryStore(tmp_path).counts()["pending"] == 2
    assert {item["id"] for item in queue.browse_page()["items"]} == {"p-archived", "other"}
