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


@pytest.mark.parametrize(
    "suffix", [".pdf", ".docx", ".xlsx", ".xls", ".pptx", ".html", ".epub", ".msg", ".ipynb"]
)
def test_document_delegates_to_local_converter(tmp_path, monkeypatch, suffix):
    path = tmp_path / ("synthetic" + suffix)
    path.write_bytes(b"synthetic")
    calls = []

    class Converter:
        def __init__(self, **kwargs):
            assert kwargs == {"enable_plugins": False}

        def convert(self, filename):
            calls.append(filename)
            return SimpleNamespace(text_content="# 合成资料\n正文")

    monkeypatch.setitem(sys.modules, "markitdown", SimpleNamespace(MarkItDown=Converter))
    assert "合成资料" in read_document(path)
    assert calls == [str(path)]


def test_missing_converter_is_actionable(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "markitdown", None)
    (tmp_path / "synthetic.pdf").write_bytes(b"synthetic")
    with pytest.raises(DocumentError, match="uv sync --extra documents"):
        read_document(tmp_path / "synthetic.pdf")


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


def test_real_html_conversion(tmp_path):
    pytest.importorskip("markitdown")
    path = tmp_path / "synthetic.html"
    path.write_text(
        "<html><body><h1>合成笔记</h1><p>用户明确表示偏好茶饮。</p></body></html>", encoding="utf-8"
    )
    text = read_document(path)
    assert "合成笔记" in text
    assert "偏好茶饮" in text
    assert "<body>" not in text


def test_real_docx_conversion(tmp_path):
    pytest.importorskip("markitdown")
    pytest.importorskip("mammoth")
    from zipfile import ZipFile

    path = tmp_path / "synthetic.docx"
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        )
        archive.writestr(
            "_rels/.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        )
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>合成用户偏好茶饮</w:t></w:r></w:p></w:body></w:document>',
        )
    assert "合成用户偏好茶饮" in read_document(path)


def test_real_xlsx_conversion_preserves_sheet_and_cells(tmp_path):
    pytest.importorskip("markitdown")
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    workbook.active.title = "合成资料"
    workbook.active.append(["日期", "偏好"])
    workbook.active.append(["2024-06", "合成茶饮"])
    path = tmp_path / "synthetic.xlsx"
    workbook.save(path)
    workbook.close()
    text = read_document(path)
    assert "合成资料" in text
    assert "2024-06" in text
    assert "合成茶饮" in text


def test_real_pptx_conversion_preserves_slide_text(tmp_path):
    pytest.importorskip("markitdown")
    pptx = pytest.importorskip("pptx")
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "合成资料"
    slide.placeholders[1].text = "用户偏好合成茶饮"
    path = tmp_path / "synthetic.pptx"
    presentation.save(path)
    assert "用户偏好合成茶饮" in read_document(path)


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
