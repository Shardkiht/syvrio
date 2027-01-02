from __future__ import annotations

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from syvrio.backend.infra.base.errors import ErrorMessage, SyvrioError

TEXT_SUFFIXES = frozenset(
    {
        ".md",
        ".markdown",
        ".txt",
        ".text",
        ".log",
        ".json",
        ".jsonl",
        ".ndjson",
        ".csv",
        ".tsv",
        ".yaml",
        ".yml",
        ".xml",
    }
)
DOCUMENT_SUFFIXES = frozenset(
    {".pdf", ".docx", ".xlsx", ".xls", ".pptx", ".html", ".htm", ".epub", ".msg", ".ipynb"}
)
SUPPORTED_SUFFIXES = TEXT_SUFFIXES | DOCUMENT_SUFFIXES
MAX_DOCUMENT_BYTES = 20 * 1024 * 1024
MAX_EXTRACTED_CHARS = 5_000_000


class DocumentError(SyvrioError, ValueError):
    """文件无法转换为可导入的文本。"""


def read_document(path: Path, *, content: bytes | None = None, filename: str | None = None) -> str:
    """读取用户指定文件；复杂格式交给本地 MarkItDown，不启用插件或云端转换。"""
    # 共享原件没有扩展名，只有这种情况才由消息中的原文件名提供格式。
    suffix = path.suffix.lower() or Path(filename or "").suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        label = suffix or "no extension"
        raise DocumentError(
            ErrorMessage.UNSUPPORTED_FILE_FORMAT_EXPORT_IT_AS_TXT_MARKDOWN_OR_A.format(label)
        )
    try:
        if (path.stat().st_size if content is None else len(content)) > MAX_DOCUMENT_BYTES:
            raise DocumentError(ErrorMessage.THE_FILE_EXCEEDS_20_MIB_SPLIT_IT_BEFORE_IMPORTING)
        if suffix in TEXT_SUFFIXES:
            raw = path.read_bytes() if content is None else content
            # 只凭 BOM 识别 UTF-16，避免把无 BOM 的普通文本误判成 UTF-16。
            encodings = (
                ("utf-16",)
                if raw.startswith((b"\xff\xfe", b"\xfe\xff"))
                else ("utf-8-sig", "gb18030")
            )
            text = None
            for encoding in encodings:
                try:
                    text = raw.decode(encoding)
                    break
                except UnicodeError:
                    continue
            if text is None or "\0" in text:
                raise DocumentError(ErrorMessage.COULD_NOT_DECODE_THE_TEXT_CONVERT_IT_TO_UTF_8)
        else:
            try:
                from markitdown import MarkItDown
            except ImportError as exc:
                raise DocumentError(
                    ErrorMessage.DOCUMENT_PARSER_IS_NOT_INSTALLED_FOR_DEVELOPMENT_RUN_UV_SYNC
                ) from exc
            converter = MarkItDown(enable_plugins=False)
            if content is None and path.suffix.lower() == suffix:
                text = converter.convert(str(path)).text_content
            else:
                # 上传文件名仅提供扩展名；转换器永远只打开这次上传的本地副本。
                with TemporaryDirectory() as folder:
                    copy = Path(folder) / ("document" + suffix)
                    if content is None:
                        shutil.copyfile(path, copy)
                    else:
                        copy.write_bytes(content)
                    text = converter.convert(str(copy)).text_content
    except DocumentError:
        raise
    except Exception as exc:
        # 不回显解析器异常里的文档片段或内部路径。
        raise DocumentError(ErrorMessage.COULD_NOT_READ_OR_PARSE_THE_FILE_CHECK_THAT_IT) from exc
    if len(text) > MAX_EXTRACTED_CHARS:
        raise DocumentError(ErrorMessage.EXTRACTED_DOCUMENT_TEXT_EXCEEDS_THE_SUPPORTED_SIZE_LIMIT)
    if not text.strip():
        raise DocumentError(
            ErrorMessage.NO_TEXT_EXTRACTED_SCANNED_DOCUMENTS_OR_IMAGES_NEED_OCR_BEFORE
        )
    return text
