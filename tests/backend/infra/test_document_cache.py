from __future__ import annotations

from io import BytesIO

import pytest

from syvrio.backend.infra.persistence import document_cache
from syvrio.backend.infra.persistence.attachments import AttachmentBatch
from syvrio.backend.infra.persistence.document_cache import (
    cached_document_text,
    document_suffix,
)
from syvrio.backend.infra.persistence.documents import DocumentError


def test_document_suffix_prefers_the_file_and_falls_back_to_the_original_name(tmp_path):
    assert document_suffix(tmp_path / "a.TXT", "ignored.md") == ".txt"
    assert document_suffix(tmp_path / "shared-object", "1. notes.MD") == ".md"


def test_upload_parse_caches_redacted_text_by_digest_suffix_and_parser(service, monkeypatch):
    service.initialize_files()
    batch = AttachmentBatch.stage(
        service.paths.attachments_dir,
        [("notes.txt", BytesIO("合成正文，密码是 SYNTHETIC-ONLY-12345".encode()))],
    )
    try:
        batch.parse_documents(service.paths)
        (item,) = batch.files
        text = cached_document_text(service.paths, digest=item.sha256, suffix=".txt")
        assert text is not None and "合成正文" in text
        assert "SYNTHETIC-ONLY-12345" not in text
        assert (service.paths.cache_dir / "documents.sqlite3").is_file()
        assert cached_document_text(service.paths, digest=item.sha256, suffix=".md") is None
        monkeypatch.setattr(document_cache, "PARSER_VERSION", "next-parser")
        assert cached_document_text(service.paths, digest=item.sha256, suffix=".txt") is None
    finally:
        batch.discard()


def test_upload_parse_skips_images_and_names_unreadable_documents(service):
    from PIL import Image

    service.initialize_files()
    image = BytesIO()
    Image.new("RGB", (1, 1)).save(image, format="PNG")
    images = AttachmentBatch.stage(
        service.paths.attachments_dir, [("shot.png", BytesIO(image.getvalue()))]
    )
    try:
        images.parse_documents(service.paths)
        digest = images.files[0].sha256
        assert cached_document_text(service.paths, digest=digest, suffix=".png") is None
    finally:
        images.discard()

    broken = AttachmentBatch.stage(
        service.paths.attachments_dir, [("broken.txt", BytesIO(b"\xff"))]
    )
    try:
        with pytest.raises(DocumentError, match="broken.txt"):
            broken.parse_documents(service.paths)
        digest = broken.files[0].sha256
        assert cached_document_text(service.paths, digest=digest, suffix=".txt") is None
    finally:
        broken.discard()


def test_reupload_of_same_document_reuses_the_upload_parse(service, monkeypatch):
    service.initialize_files()
    content = b"synthetic reusable document"
    first = AttachmentBatch.stage(service.paths.attachments_dir, [("notes.txt", BytesIO(content))])
    try:
        first.parse_documents(service.paths)
    finally:
        first.discard()
    monkeypatch.setattr(
        "syvrio.backend.infra.persistence.attachments.read_document",
        lambda *args, **kwargs: pytest.fail("reparsed a cached document"),
    )
    second = AttachmentBatch.stage(service.paths.attachments_dir, [("notes.txt", BytesIO(content))])
    try:
        second.parse_documents(service.paths)
    finally:
        second.discard()


def test_invalid_digest_is_rejected(service):
    with pytest.raises(DocumentError, match="checksum"):
        cached_document_text(service.paths, digest="not-a-digest", suffix=".txt")
