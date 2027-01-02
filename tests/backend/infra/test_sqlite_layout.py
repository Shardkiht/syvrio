from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.persistence.paths import RuntimeBindingError, bind_runtime, validate_paths
from syvrio.backend.modules.memory import MemoryContext
from syvrio.backend.modules.memory.repo.store import MemoryStore


def test_index_inputs_and_pending_are_independent(service):
    entry = service.store.append(
        "events",
        "A synthetic exhibit",
        context=MemoryContext(
            location="Synthetic Harbor", emotion={"event": "delighted", "recollection": "nostalgic"}
        ),
    )
    assert entry.index_text == "\n".join((entry.text, "Synthetic Harbor", "delighted", "nostalgic"))
    assert entry.embedding_text == entry.text
    for query in ("exhibit", "Harbor", "delighted", "nostalgic"):
        assert service.recall(query)[0].id == entry.id
    from syvrio.backend.modules.memory import MemoryDraft

    before = service.store.revision()
    service.create_pending(MemoryDraft(topic="events", text="unreviewed"), "Confirm?", [])
    assert service.store.revision() == before and service.recall("unreviewed") == []
    service.store.set_status(entry.id, "deprecated")
    assert not service.recall("delighted")


def test_relative_topics_disambiguate_equal_stems(tmp_path):
    store = MemoryStore(tmp_path)
    a = store.append("work/notes", "synthetic first")
    b = store.append("education/notes", "synthetic second")
    assert a.topic != b.topic and store.entries(a.topic) == [a] and store.entries(b.topic) == [b]
    with pytest.raises(ValueError, match="(?i)ambiguous"):
        store.entries("notes")


def test_runtime_binding_preserves_paired_state_and_refuses_another_vault(tmp_path):
    from syvrio.backend.modules.system import prepare_vault_runtime

    paths = SyvrioPaths(tmp_path / "first", tmp_path / "runtime")
    marker = paths.state_dir / "vault-binding.json"
    marker.parent.mkdir(parents=True)
    binding = json.dumps({"version": 2, "vault": str(paths.vault_dir)}, indent=2).encode()
    marker.write_bytes(binding)
    cache = paths.log_dir / "diagnostic.log"
    cache.parent.mkdir()
    cache.write_bytes(b"synthetic index")
    prepare_vault_runtime(paths)
    with pytest.raises(RuntimeBindingError, match="different Vault"):
        prepare_vault_runtime(SyvrioPaths(tmp_path / "other", paths.runtime_dir))
    assert marker.read_bytes() == binding and cache.read_bytes() == b"synthetic index"


@pytest.mark.parametrize(
    "contents", [b"{", b"null", b'{"version":1}', b'{"version":2,"vault":"relative"}']
)
def test_damaged_runtime_binding_is_preserved(tmp_path, contents):
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime")
    marker = paths.state_dir / "vault-binding.json"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(contents)
    with pytest.raises(RuntimeBindingError, match="Invalid Runtime binding"):
        bind_runtime(paths)
    assert marker.read_bytes() == contents


@pytest.mark.parametrize("ordinary", [r"C:\data", r"\\server\share\data"])
def test_windows_runtime_compares_extended_and_ordinary_names(ordinary):
    from pathlib import PureWindowsPath

    from syvrio.backend.infra.persistence.paths import _comparison_path

    extended = (
        "\\\\?\\UNC\\" + ordinary[2:] if ordinary.startswith("\\\\") else "\\\\?\\" + ordinary
    )
    root = PureWindowsPath(ordinary) / "runtime"
    extended_root = PureWindowsPath(extended) / "runtime"
    assert _comparison_path(root / "jobs" / "background-memory").is_relative_to(
        _comparison_path(extended_root)
    )
    assert _comparison_path(extended_root / "jobs" / "background-memory").is_relative_to(
        _comparison_path(root)
    )
    assert not _comparison_path(PureWindowsPath(extended) / "runtime-other").is_relative_to(
        _comparison_path(root)
    )


def test_runtime_validation_checks_the_resolved_child(tmp_path, monkeypatch):
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime")
    validate_paths(paths)
    invalid = paths.lock_dir
    resolve = Path.resolve

    def redirected(path, *args, **kwargs):
        return tmp_path / "outside" if path == invalid else resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", redirected)
    with pytest.raises(ValueError, match="outside Runtime"):
        validate_paths(paths)


@pytest.mark.skipif(os.name != "nt", reason="模拟 Windows 解析不存在子目录时返回的扩展盘符路径")
@pytest.mark.parametrize("member", ["runtime-lock", "attachments", "database"])
def test_storage_accepts_extended_name_for_missing_windows_child(tmp_path, monkeypatch, member):
    from syvrio.backend.infra.persistence.database import database_path, transaction

    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime")
    missing = {
        "runtime-lock": paths.lock_dir,
        "attachments": paths.attachments_dir,
        "database": database_path(paths),
    }[member]
    resolve = Path.resolve

    def extended(path, *args, **kwargs):
        result = resolve(path, *args, **kwargs)
        if path != missing or str(result).startswith("\\\\?\\"):
            return result
        return (
            Path("\\\\?\\UNC\\" + str(result)[2:])
            if str(result).startswith("\\\\")
            else Path("\\\\?\\" + str(result))
        )

    monkeypatch.setattr(Path, "resolve", extended)
    validate_paths(paths)
    with transaction(paths) as db:
        assert db.execute("SELECT 1").fetchone()[0] == 1


def _legacy_retry_chain_db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(
        """
        CREATE TABLE sessions (id TEXT PRIMARY KEY, undistilled INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE session_events (
            seq INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            message_id TEXT,
            role TEXT,
            at TEXT NOT NULL DEFAULT '2026-01-01T00:00:00Z',
            distilled INTEGER NOT NULL DEFAULT 0,
            content TEXT,
            payload TEXT NOT NULL DEFAULT '{}',
            turn_root TEXT,
            attempt_id TEXT
        );
        CREATE TABLE attachments (session_id TEXT, message_id TEXT, name TEXT, sha256 TEXT);
        CREATE TABLE search_signatures (
            event_id INTEGER PRIMARY KEY, c0 INTEGER, c1 INTEGER, p0 INTEGER, p1 INTEGER,
            ready INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    db.execute("INSERT INTO sessions(id, undistilled) VALUES ('s1', 4)")

    def add(
        seq: int,
        kind: str,
        *,
        message_id: str | None = None,
        role: str | None = None,
        content: str | None = None,
        payload: dict | None = None,
        distilled: int = 0,
        active: int = 1,
    ) -> None:
        db.execute(
            """INSERT INTO session_events
               (seq, session_id, kind, active, message_id, role, content, payload, distilled)
               VALUES (?, 's1', ?, ?, ?, ?, ?, ?, ?)""",
            (
                seq,
                kind,
                active,
                message_id,
                role,
                content,
                json.dumps(payload or {}),
                distilled,
            ),
        )

    # 旧版带插话用户消息的重试链：u1 两个用户消息对应 u2 的两个最终消息。
    add(1, "message", message_id="u1_root", role="user", content="hello", distilled=1)
    add(
        2,
        "message",
        message_id="u1_extra",
        role="user",
        content="extra",
        payload={"turn_root": "u1_root"},
    )
    add(
        3,
        "tool",
        message_id="t1",
        content="tool output",
        payload={"turn_undo_recorded": True, "other": 1},
    )
    add(4, "assistant", message_id="a1", content="old answer")
    add(5, "undo", message_id="undo1", payload={"message_id": "u1_root"})
    add(6, "distilled", message_id="d1", payload={"up_to": "u1_extra"})
    add(7, "message", message_id="u2_root", role="user", content="hello")
    add(
        8,
        "message",
        message_id="u2_extra",
        role="user",
        content="extra",
        payload={"turn_root": "u2_root"},
    )
    add(9, "assistant", message_id="a2", content="final answer")
    add(
        10,
        "summary",
        message_id="sum1",
        content="summary",
        payload={"covered_records": 2, "distilled_ids": ["u1_root", "u1_extra"]},
    )
    db.commit()
    return db


def test_retry_chain_migration_maps_extra_user_distillation_targets():
    from syvrio.backend.infra.persistence.database import _migrate_session_retry_chains

    db = _legacy_retry_chain_db()
    try:
        _migrate_session_retry_chains(db, "s1")
        rows = db.execute(
            "SELECT seq, kind, message_id, content, payload, distilled, turn_root FROM session_events ORDER BY seq"
        ).fetchall()
        by_id = {str(r["message_id"]): r for r in rows if r["message_id"]}
        assert "u1_root" not in by_id and "u1_extra" not in by_id
        assert (by_id["u2_root"]["turn_root"], by_id["u2_root"]["distilled"]) == ("u2_root", 1)
        assert (by_id["u2_extra"]["turn_root"], by_id["u2_extra"]["distilled"]) == ("u2_root", 1)
        assert json.loads(by_id["d1"]["payload"])["up_to"] == "u2_extra"
        assert json.loads(by_id["sum1"]["payload"])["distilled_ids"] == ["u2_root", "u2_extra"]
        assert db.execute("SELECT undistilled FROM sessions WHERE id='s1'").fetchone()[0] == 0
    finally:
        db.close()


def test_retry_chain_migration_clears_undo_recorded_on_prior_tool_rows():
    from syvrio.backend.infra.persistence.database import _migrate_session_retry_chains

    db = _legacy_retry_chain_db()
    try:
        _migrate_session_retry_chains(db, "s1")
        tool = db.execute(
            "SELECT payload, attempt_id, active FROM session_events WHERE message_id='t1'"
        ).fetchone()
        assert json.loads(tool["payload"]) == {"other": 1}
        assert (tool["attempt_id"], tool["active"]) == ("u1_root", 0)
    finally:
        db.close()
