import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from io import BytesIO
from pathlib import Path

import pytest

from syvrio.backend.infra.persistence.attachment_objects import cleanup, original_path
from syvrio.backend.infra.persistence.attachments import AttachmentBatch
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.infra.persistence.documents import DocumentError
from syvrio.backend.modules.sessions.repo.store import SessionStore


def test_concurrent_bindings_share_bytes_and_release_only_last_reference(service, monkeypatch):
    root = service.paths.attachments_dir
    store = SessionStore(service.paths)

    def attach(i):
        session = store.create()
        batch = AttachmentBatch.stage(
            root,
            [(f"file-{i}.txt", BytesIO(b"common bytes")), ("renamed.md", BytesIO(b"common bytes"))],
        )
        assert len(batch.files) == 1
        with batch.sending(service.paths):
            store.append(
                session,
                dict(
                    type="message",
                    role="user",
                    content="synthetic",
                    attachments=[asdict(batch.files[0])],
                ),
            )
        return session, batch

    with ThreadPoolExecutor(max_workers=6) as pool:
        bindings = list(pool.map(attach, range(6)))
    first = bindings[0][1]
    original = original_path(root, first.files[0].sha256)
    assert len({next(iter(b.documents().values())) for _, b in bindings}) == 1
    for s, _ in bindings[:-1]:
        store.set_archived(s.id, True)
        store.delete(s.id, archived=True)
        assert original.read_bytes() == b"common bytes"
    last = bindings[-1][0]
    store.set_archived(last.id, True)
    real_unlink = type(original).unlink

    def fail(path, *a, **kw):
        if path == original:
            raise OSError("simulated cleanup failure")
        return real_unlink(path, *a, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(type(original), "unlink", fail)
        store.delete(last.id, archived=True)
    assert original.exists() and not store.exists(last.id, archived=True)
    cleanup(service.paths)
    assert not original.exists()


def test_same_name_and_length_with_different_bytes_are_distinct(tmp_path):
    batch = AttachmentBatch.stage(
        tmp_path / "attachments", [("notes.txt", BytesIO(b"one")), ("notes.txt", BytesIO(b"two"))]
    )
    assert len({item.sha256 for item in batch.files}) == 2
    batch.discard()


def test_failed_send_does_not_remove_another_senders_original(service):
    store = SessionStore(service.paths)
    session = store.create()

    def stage(name):
        return AttachmentBatch.stage(store.attachments_dir, [(name, BytesIO(b"shared data"))])

    previous = store.create()
    old = stage("old.md")
    with old.sending(service.paths):
        store.append(
            previous,
            {
                "type": "message",
                "role": "user",
                "content": "old",
                "attachments": [asdict(old.files[0])],
            },
        )
    store.set_archived(previous.id, True)
    first, second = stage("first.txt"), stage("second.md")
    (item,) = second.files
    path = original_path(store.attachments_dir, item.sha256)
    with second.sending(service.paths):
        with pytest.raises(RuntimeError), first.sending(service.paths):
            with ThreadPoolExecutor(max_workers=1) as pool:
                assert pool.submit(store.delete, previous.id, archived=True).result(timeout=10)
            assert path.read_bytes() == b"shared data"
            raise RuntimeError("interrupted before message commit")
        cleanup(service.paths)
        assert path.read_bytes() == b"shared data"
        store.append(
            session,
            {"type": "message", "role": "user", "content": "test", "attachments": [asdict(item)]},
        )
    with transaction(service.paths, write=False) as db:
        assert list(map(tuple, db.execute("SELECT name,size,sha256 FROM attachments"))) == [
            (item.name, item.size, item.sha256)
        ]
        assert not db.execute("SELECT 1 FROM file_cleanup").fetchone()
    assert path.is_file()


def test_resend_after_last_reference_deleted_is_rejected(service, monkeypatch):
    store = SessionStore(service.paths)
    session = store.create()
    batch = AttachmentBatch.stage(store.attachments_dir, [("notes.txt", BytesIO(b"original"))])
    with batch.sending(service.paths):
        store.append(
            session,
            {
                "type": "message",
                "role": "user",
                "content": "old",
                "attachments": [asdict(batch.files[0])],
            },
        )

    def unexpected_read(*args, **kwargs):
        pytest.fail("an immutable original should not be read again just to bind a message")

    with monkeypatch.context() as patch:
        patch.setattr("hashlib.file_digest", unexpected_read)
        with batch.sending(service.paths):
            store.append(
                session,
                {
                    "type": "message",
                    "role": "user",
                    "content": "again",
                    "attachments": [asdict(batch.files[0])],
                },
            )
    store.set_archived(session.id, True)
    assert store.delete(session.id, archived=True)
    with pytest.raises(DocumentError, match="missing or changed"), batch.sending(service.paths):
        pytest.fail("missing original was accepted for a second send")


def _crash_after_publish(vault, committed):
    import os

    store = SessionStore(Path(vault))
    batch = AttachmentBatch.stage(store.attachments_dir, [("sample.txt", BytesIO(b"pending data"))])
    with batch.sending(store.paths):
        if committed:
            store.append(
                store.create(),
                {
                    "type": "message",
                    "role": "user",
                    "content": "done",
                    "attachments": [asdict(batch.files[0])],
                },
            )
        os._exit(23)


@pytest.mark.parametrize("committed", [False, True])
def test_restart_only_collects_uncommitted_originals(tmp_path, committed):
    store = SessionStore(tmp_path)
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            "from tests.backend.infra.test_attachment_objects import _crash_after_publish; import sys; _crash_after_publish(sys.argv[1], bool(int(sys.argv[2])))",
            str(tmp_path),
            str(int(committed)),
        ],
        timeout=45,
    )
    assert child.returncode == 23
    with transaction(store.paths, write=False) as db:
        (digest,) = db.execute(
            "SELECT object_id FROM file_cleanup WHERE kind='attachment'"
        ).fetchone()
        assert bool(db.execute("SELECT 1 FROM attachments").fetchone()) == committed
    path = original_path(store.attachments_dir, digest)
    assert path.read_bytes() == b"pending data"
    store.recover_deletions()
    assert path.exists() == committed
    assert not list((store.attachments_dir / ".incoming").iterdir())
    assert store.verify_attachments() == (int(committed), [])
    with transaction(store.paths, write=False) as db:
        assert not db.execute("SELECT 1 FROM file_cleanup").fetchone()


def test_original_path_accepts_a_symlinked_root(tmp_path):
    """root 本身经符号链接给出时不应被误判为重定向目标。"""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"cannot create symlinks without privilege: {error}")

    digest = "a" * 64
    assert original_path(link / "attachments", digest) == (
        link / "attachments" / "objects" / "aa" / digest
    )


def test_original_path_rejects_a_redirected_object(tmp_path):
    """objects 下的原件被替换成符号链接时必须拒绝。"""
    root = tmp_path / "attachments"
    digest = "b" * 64
    target = root / "objects" / digest[:2] / digest
    target.parent.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_bytes(b"other")
    try:
        target.symlink_to(elsewhere)
    except OSError as error:
        pytest.skip(f"cannot create symlinks without privilege: {error}")

    with pytest.raises(DocumentError, match="Redirected attachment object"):
        original_path(root, digest)


def test_model_content_with_empty_text_omits_blank_prompt(tmp_path):
    """纯附件/纯图片消息不注入占位文本，也不带多余空 text 段或前导空行。"""
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (1, 1), color=(255, 0, 0)).save(buf, format="PNG")
    store = SessionStore(tmp_path)
    img_batch = AttachmentBatch.stage(
        store.attachments_dir, [("shot.png", BytesIO(buf.getvalue()))]
    )
    img_parts = img_batch.model_content("")
    assert isinstance(img_parts, list)
    assert len(img_parts) == 2
    assert img_parts[0] == {"type": "text", "text": "shot.png"}
    assert img_parts[1]["type"] == "image_url"

    doc_batch = AttachmentBatch.stage(store.attachments_dir, [("notes.txt", BytesIO(b"hello"))])
    doc_text = doc_batch.model_content("")
    assert isinstance(doc_text, str)
    assert doc_text.startswith("附件文档（使用 read_file 查看）：\n1. notes.txt")


def test_image_without_detected_format_is_rejected_and_staging_cleaned(tmp_path, monkeypatch):
    import syvrio.backend.infra.persistence.attachments as attachments

    class ImageWithoutFormat:
        format = None
        width = height = 1

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def verify(self):
            return None

    monkeypatch.setattr(attachments.Image, "open", lambda path: ImageWithoutFormat())
    root = tmp_path / "attachments"
    with pytest.raises(DocumentError, match="Invalid or oversized image attachment"):
        AttachmentBatch.stage(root, [("photo.png", BytesIO(b"synthetic"))])
    incoming = root / ".incoming"
    assert not incoming.exists() or not list(incoming.iterdir())


def test_snapshot_zip_rejects_uncompressed_size_over_limit(tmp_path, monkeypatch):
    import zipfile

    from syvrio.backend.infra.persistence import backup

    archive = tmp_path / "snapshot.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(backup.MANIFEST_FILENAME, b"{}")
        zf.writestr(backup.DATABASE_FILENAME, b"\0" * 4096)
    monkeypatch.setattr(backup, "MAX_SNAPSHOT_UNCOMPRESSED_BYTES", 1024)
    staging = tmp_path / "staging"
    staging.mkdir()
    with pytest.raises(ValueError, match="uncompressed size limit"):
        backup._extract_snapshot_zip(archive, staging)
    assert not list(staging.iterdir())
