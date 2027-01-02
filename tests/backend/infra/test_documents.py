from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from syvrio.backend.infra.persistence.documents import DocumentError, read_document

pytestmark = pytest.mark.cli


# 编码探测与后缀路由相互独立：.txt 覆盖全部编码，其余后缀各留一个代表组合，
# 不再跑「后缀 × 编码」的全排列。
@pytest.mark.parametrize(
    ("suffix", "encoding"),
    [(".txt", encoding) for encoding in ("utf-8-sig", "utf-16", "gb18030")]
    + [(suffix, "utf-8-sig") for suffix in (".MD", ".json", ".jsonl", ".csv", ".yaml", ".xml")],
)
def test_text_import_preserves_roles_and_dates(tmp_path, suffix, encoding):
    path = tmp_path / ("conversation" + suffix)
    text = '2024-06-01\n{"role":"user","content":"我喜欢合成茶饮"}\n{"role":"assistant","content":"仅为建议"}'
    path.write_bytes(text.encode(encoding))
    assert read_document(path) == text


@pytest.mark.parametrize("content", [b"", b" \n", b"abc\x00def", b"\xff"])
def test_unreadable_or_empty_text_is_rejected(tmp_path, content):
    path = tmp_path / "synthetic.txt"
    path.write_bytes(content)
    with pytest.raises(DocumentError):
        read_document(path)


def test_unsupported_format_is_not_sent_as_text(tmp_path):
    with pytest.raises(DocumentError, match="Unsupported file format"):
        read_document(tmp_path / "synthetic.exe")


def test_conversion_errors_do_not_echo_document_content(tmp_path, monkeypatch):
    (tmp_path / "synthetic.pdf").write_bytes(b"synthetic")

    class Converter:
        def __init__(self, **kwargs):
            pass

        def convert(self, filename):
            raise ValueError("synthetic-private-fragment")

    monkeypatch.setitem(sys.modules, "markitdown", SimpleNamespace(MarkItDown=Converter))
    with pytest.raises(DocumentError) as error:
        read_document(tmp_path / "synthetic.pdf")
    assert "synthetic-private-fragment" not in str(error.value)


def test_extracted_text_over_limit_is_rejected(tmp_path, monkeypatch):
    import syvrio.backend.infra.persistence.documents as documents

    path = tmp_path / "synthetic.pdf"
    path.write_bytes(b"synthetic")

    class Converter:
        def __init__(self, **kwargs):
            pass

        def convert(self, filename):
            return SimpleNamespace(text_content="x" * 11)

    monkeypatch.setitem(sys.modules, "markitdown", SimpleNamespace(MarkItDown=Converter))
    monkeypatch.setattr(documents, "MAX_EXTRACTED_CHARS", 10)
    with pytest.raises(DocumentError, match="size limit"):
        documents.read_document(path)


def test_shared_document_copy_does_not_read_original_into_memory(tmp_path, monkeypatch):
    import shutil
    from pathlib import Path

    import syvrio.backend.infra.persistence.documents as documents

    shared = tmp_path / "stored-blob"
    shared.write_bytes(b"synthetic")
    copies: list[tuple[Path, Path]] = []
    original_copyfile = shutil.copyfile

    def copyfile(source, target):
        copies.append((Path(source), Path(target)))
        return original_copyfile(source, target)

    class Converter:
        def __init__(self, **kwargs):
            pass

        def convert(self, filename):
            assert Path(filename).suffix == ".pdf"
            return SimpleNamespace(text_content="ok")

    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(self):
        if self == shared:
            pytest.fail("shared document must not be read into memory")
        return original_read_bytes(self)

    monkeypatch.setattr(documents.shutil, "copyfile", copyfile)
    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    monkeypatch.setitem(sys.modules, "markitdown", SimpleNamespace(MarkItDown=Converter))
    assert documents.read_document(shared, filename="synthetic.pdf") == "ok"
    assert len(copies) == 1 and copies[0][0] == shared
