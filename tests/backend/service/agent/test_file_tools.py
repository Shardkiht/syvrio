from __future__ import annotations

import pytest

from syvrio.backend.modules.chat.service.file_tools import document_paths, file_handlers
from syvrio.backend.modules.chat.service.tools import build_tools
from syvrio.backend.modules.memory import Candidate
from syvrio.backend.modules.sessions.repo.store import SessionStore

pytestmark = pytest.mark.agent


def test_paths_require_explicit_absolute_path_and_preserve_spaces(tmp_path):
    path = tmp_path / "synthetic conversation.JSONL"
    assert document_paths(f'分析 "{path}"，只读不写') == [path.resolve()]
    assert document_paths("分析 relative.txt 和 https://example.invalid/file.pdf") == []


def test_file_reads_are_complete_by_default_and_paged_on_request(service, tmp_path):
    path = tmp_path / "synthetic.txt"
    text = "合成个人资料。" * 3000
    path.write_text(text, encoding="utf-8")
    handlers = file_handlers(service, [path])
    with pytest.raises(ValueError, match="explicitly provided in this user message"):
        handlers["read_file"]({"path": str(tmp_path / "other.txt")})
    full = handlers["read_file"]({"path": str(path)})
    assert full["text"] == text and full["total_chars"] == len(text) and full["next_offset"] is None
    assert handlers["read_file"]({"path": str(path), "offset": 7})["text"] == text[7:]
    for invalid in (0, -1, True, 2.5):
        with pytest.raises(ValueError, match="length"):
            handlers["read_file"]({"path": str(path), "length": invalid})
    pieces = []
    offset = 0
    while offset is not None:
        result = handlers["read_file"]({"path": str(path), "offset": offset, "length": 617})
        assert result["text"] == text[offset : offset + 617]
        pieces.append(result["text"])
        offset = result["next_offset"]
    assert "".join(pieces) == text


def test_file_read_redacts_before_tool_output(service, tmp_path):
    path = tmp_path / "synthetic.txt"
    path.write_text("密码是 SYNTHETIC-ONLY-12345", encoding="utf-8")
    result = file_handlers(service, [path])["read_file"]({"path": str(path)})
    assert "SYNTHETIC-ONLY-12345" not in str(result)


def test_import_is_preview_by_default_and_reports_remaining_chunks(service, tmp_path, monkeypatch):
    path = tmp_path / "synthetic.txt"
    path.write_text("合成笔记" * 2000, encoding="utf-8")
    from syvrio.backend.modules.chat.service.evidence import RecallContext

    calls = []
    candidate = Candidate(text="合成用户偏好茶饮", topic="preferences")

    def prepare(text, *, llm_config):
        assert llm_config is service.config.llm
        calls.append(text)
        return service.evidence_version(include_pending=True), [candidate]

    monkeypatch.setattr(service, "prepare_import", prepare)
    sessions = SessionStore(service.paths)
    session = sessions.create()
    sessions.append(
        session, {"type": "message", "role": "user", "content": "请导入附件", "id": "m-file"}
    )
    evidence = RecallContext(service)
    handler = file_handlers(service, [path], evidence=evidence, session=session)["import_file"]
    args = {"path": str(path)}
    result = handler(args)
    assert result["next_chunk"] == 2 and result["drafts"][0]["text"] == candidate.text
    assert service.store.entries() == []
    evidence.begin_model_request()
    review = handler({**args, "apply": True})
    assert review["status"] == "review_required" and service.store.entries() == []
    evidence.begin_model_request()
    result = handler({**args, "apply": True})
    assert result["mode"] == "applied" and len(calls) == 1
    assert service.store.entries()[0].source_message_id == "m-file"


def test_tool_registration_is_scoped_to_current_turn(service, tmp_path):
    session = SessionStore(service.config.vault).create()
    assert "read_file" not in build_tools(service, session, config=service.config)._tools
    tools = build_tools(
        service, session, config=service.config, file_paths=[tmp_path / "synthetic.txt"]
    )
    assert tools._tools["import_file"].mutating
    assert not tools.execute("read_file", {"path": str(tmp_path / "not-granted.txt")}).ok


def test_uploaded_document_is_read_from_the_upload_parse_without_reopening(service, monkeypatch):
    from dataclasses import asdict
    from io import BytesIO

    from syvrio.backend.infra.persistence.attachments import AttachmentBatch

    service.initialize_files()
    store = SessionStore(service.paths)
    session = store.create()
    batch = AttachmentBatch.stage(
        service.paths.attachments_dir,
        [("notes.txt", BytesIO("合成正文，密码是 SYNTHETIC-ONLY-12345".encode()))],
    )
    batch.parse_documents(service.paths)
    with batch.sending(service.paths):
        store.append(
            session,
            {
                "type": "message",
                "role": "user",
                "content": "看这个附件",
                "attachments": [asdict(batch.files[0])],
            },
        )
    documents = batch.documents()
    assert not next(iter(documents.values())).suffix
    monkeypatch.setattr(
        "syvrio.backend.modules.chat.service.file_tools.read_document",
        lambda *args, **kwargs: pytest.fail("reopened an uploaded document"),
    )
    result = file_handlers(service, documents)["read_file"]({"path": "1. notes.txt"})
    assert "合成正文" in result["text"] and "SYNTHETIC-ONLY-12345" not in result["text"]


def test_local_document_parse_is_cached_until_the_file_changes(service, tmp_path, monkeypatch):
    from syvrio.backend.modules.chat.service import file_tools

    path = tmp_path / "synthetic.txt"
    path.write_text("第一版合成笔记", encoding="utf-8")
    first = file_handlers(service, [path])["read_file"]({"path": str(path)})
    assert first["text"] == "第一版合成笔记"
    with monkeypatch.context() as patch:
        patch.setattr(
            file_tools,
            "read_document",
            lambda *args, **kwargs: pytest.fail("reparsed an unchanged document"),
        )
        again = file_handlers(service, [path])["read_file"]({"path": str(path)})
        assert again["text"] == first["text"]
    path.write_text("第二版合成笔记", encoding="utf-8")
    changed = file_handlers(service, [path])["read_file"]({"path": str(path)})
    assert changed["text"] == "第二版合成笔记"


def test_tool_registry_passes_cancel_and_bounds_mutating_timeout():
    import time
    from threading import Event

    from syvrio.backend.infra.llm import GenerationCancelled
    from syvrio.backend.modules.chat.models import ToolOutcome, ToolSpec
    from syvrio.backend.modules.chat.service.registry import ToolRegistry

    registry = ToolRegistry()
    registry.mutating_wait_timeout = 0.2
    entered, release = Event(), Event()
    seen = []

    def handler(arguments, *, cancel=None):
        seen.append(cancel)
        entered.set()
        release.wait(5)
        return ToolOutcome(True, "ok", "ok")

    registry.register(ToolSpec("slow", "", {}, handler, timeout=0.15, mutating=True))
    cancel = Event()
    started = time.monotonic()
    try:
        outcome = registry.execute("slow", {}, cancel=cancel)
        elapsed = time.monotonic() - started
        assert entered.is_set() and seen == [cancel]
        assert not outcome.ok and elapsed < 1.5
    finally:
        release.set()
    assert GenerationCancelled  # imported for paired cancellation tests below


def test_preview_import_timeout_does_not_wait_for_mutating_fallback(service, tmp_path, monkeypatch):
    import time
    from threading import Event

    path = tmp_path / "synthetic.txt"
    path.write_text("合成预览内容", encoding="utf-8")
    session = SessionStore(service.paths).create()
    tools = build_tools(service, session, config=service.config, file_paths=[path])
    tools._tools["import_file"].timeout = 0.25
    tools.mutating_wait_timeout = 3.0
    entered, release = Event(), Event()

    def prepare(text, *, llm_config):
        entered.set()
        release.wait(5)
        return service.evidence_version(include_pending=True), []

    monkeypatch.setattr(service, "prepare_import", prepare)
    started = time.monotonic()
    try:
        outcome = tools.execute("import_file", {"path": str(path)})
        elapsed = time.monotonic() - started
        assert entered.is_set()
        assert not outcome.ok and elapsed < 1.5
    finally:
        release.set()


def test_import_file_propagates_cancel_and_registry_short_circuits(service, tmp_path, monkeypatch):
    from threading import Event

    from syvrio.backend.infra.llm import GenerationCancelled
    from syvrio.backend.modules.chat.models import ToolOutcome, ToolSpec
    from syvrio.backend.modules.chat.service.registry import ToolRegistry

    path = tmp_path / "synthetic.txt"
    path.write_text("合成导入内容", encoding="utf-8")
    cancel = Event()
    seen = []

    def prepare(text, *, llm_config, cancel=None):
        seen.append(cancel)
        return service.evidence_version(include_pending=True), [
            Candidate(text="合成事实", topic="x")
        ]

    monkeypatch.setattr(service, "prepare_import", prepare)
    handler = file_handlers(service, [path])["import_file"]
    result = handler({"path": str(path)}, cancel=cancel)
    assert seen == [cancel] and result["drafts"][0]["text"] == "合成事实"
    cancel.set()
    with pytest.raises(GenerationCancelled):
        handler({"path": str(path)}, cancel=cancel)

    registry = ToolRegistry()
    calls = []

    def blocked(arguments, *, cancel=None):
        calls.append(1)
        return ToolOutcome(True, "ok", "ok")

    registry.register(ToolSpec("cancel_me", "", {}, blocked))
    outcome = registry.execute("cancel_me", {}, cancel=cancel)
    assert not outcome.ok and not calls


def test_tool_cancel_interrupts_readonly_wait_with_fixed_message():
    import threading
    from threading import Event

    from syvrio.backend.infra.llm import GenerationCancelled
    from syvrio.backend.modules.chat.models import ToolOutcome, ToolSpec
    from syvrio.backend.modules.chat.service.registry import ToolRegistry

    assert GenerationCancelled
    registry = ToolRegistry()
    entered, release, cancel = Event(), Event(), Event()

    def handler(arguments, *, cancel=None):
        entered.set()
        release.wait(5)
        return ToolOutcome(True, "ok", "ok")

    registry.register(ToolSpec("slow", "", {}, handler, timeout=5, mutating=False))
    cancel_timer = threading.Timer(0.05, cancel.set)
    cancel_timer.start()
    try:
        outcome = registry.execute("slow", {}, cancel=cancel)
    finally:
        release.set()
        cancel_timer.cancel()
    assert entered.is_set()
    assert outcome.ok is False
    assert "cancelled" in outcome.display.lower()
    assert "stopped by user" not in outcome.display.lower()


def test_tool_cancel_waits_for_started_mutating_tool_to_finish():
    import threading
    from threading import Event

    from syvrio.backend.modules.chat.models import ToolOutcome, ToolSpec
    from syvrio.backend.modules.chat.service.registry import ToolRegistry

    registry = ToolRegistry()
    entered, release, cancel, done = Event(), Event(), Event(), Event()
    result = {}

    def handler(arguments, *, cancel=None):
        entered.set()
        release.wait(5)
        return ToolOutcome(True, "committed", "committed")

    registry.register(ToolSpec("write", "", {}, handler, timeout=5, mutating=True))

    def run():
        result["outcome"] = registry.execute("write", {}, cancel=cancel)
        done.set()

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert entered.wait(5)
    cancel.set()
    threading.Timer(0.1, release.set).start()
    assert done.wait(5)
    assert result["outcome"].ok is True
    assert result["outcome"].content == "committed"
