"""单条会话的可读 Markdown 导出与下载响应头辅助函数。"""

from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import quote

from syvrio.backend.infra.base.time import utc_timestamp

_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]+')
_WHITESPACE_RE = re.compile(r"\s+")
_MAX_FILENAME_STEM = 80


def safe_markdown_filename(stem: str, fallback: str = "export") -> str:
    """将标题或标识转换为安全的 .md 文件名，保留可读字符供 RFC 5987 使用。"""
    cleaned = _UNSAFE_FILENAME_RE.sub("", (stem or "").strip())
    cleaned = _WHITESPACE_RE.sub("-", cleaned).strip(" .-_")
    if len(cleaned) > _MAX_FILENAME_STEM:
        cleaned = cleaned[:_MAX_FILENAME_STEM].rstrip(" .-_")
    if not cleaned:
        fallback_clean = _UNSAFE_FILENAME_RE.sub("", (fallback or "").strip()).strip(" .-_")
        cleaned = fallback_clean[:_MAX_FILENAME_STEM] or "export"
    return cleaned if cleaned.lower().endswith(".md") else f"{cleaned}.md"


def markdown_download_headers(filename: str) -> dict[str, str]:
    """构建带 ASCII 回退与 RFC 5987 UTF-8 文件名的 Markdown 下载响应头。"""
    normalized = safe_markdown_filename(filename, fallback="export")
    stem = normalized[:-3] if normalized.lower().endswith(".md") else normalized
    ascii_stem = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in {'"', "\\"} else "_" for ch in stem
    )
    ascii_stem = re.sub(r"_+", "_", ascii_stem).strip(" .-_") or "export"
    ascii_name = f"{ascii_stem}.md"
    encoded = quote(normalized, safe="")
    return {
        "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }


def _attachment_names(item: dict) -> list[str]:
    names: list[str] = []
    for attachment in item.get("attachments") or ():
        if isinstance(attachment, dict):
            name = str(attachment.get("name") or "").strip()
            if name:
                names.append(name)
    return names


def _tool_call_names(item: dict) -> list[str]:
    names: list[str] = []
    for call in item.get("tool_calls") or ():
        if isinstance(call, dict):
            name = str(call.get("name") or "").strip()
            if name:
                names.append(name)
    return names


def _item_heading(item: dict) -> str | None:
    role = item.get("role")
    kind = item.get("type")
    if role == "user" or (kind == "message" and role == "user"):
        return "## User"
    if role == "assistant" or kind == "assistant":
        return "## Assistant"
    if role == "summary" or kind == "summary":
        return "## Summary"
    return None


def format_session_markdown(
    title: str,
    *,
    session_id: str,
    started_at: str,
    updated_at: str,
    summary: str | None,
    items: Sequence[dict],
    exported_at: str | None = None,
) -> str:
    """将单条会话记录格式化为清晰可读的 Markdown 文档。"""
    heading = (title or "").strip() or "Untitled conversation"
    export_stamp = exported_at or utc_timestamp()

    meta_lines = [f"- Session ID: `{session_id}`"]
    if started_at:
        meta_lines.append(f"- Started: {started_at}")
    if updated_at:
        meta_lines.append(f"- Updated: {updated_at}")
    meta_lines.append(f"- Exported: {export_stamp}")

    sections: list[str] = [f"# {heading}", "\n".join(meta_lines)]

    clean_summary = (summary or "").strip()
    if clean_summary:
        sections.append(f"## Summary\n\n{clean_summary}")

    seen_inline_summary = False
    for item in items:
        role_heading = _item_heading(item)
        if role_heading is None:
            continue
        content = str(item.get("content") or "").strip()
        if role_heading == "## Summary":
            if clean_summary and not seen_inline_summary and content == clean_summary:
                seen_inline_summary = True
                continue
        attachments = _attachment_names(item)
        tools = _tool_call_names(item) if role_heading == "## Assistant" else []
        at = str(item.get("at") or "").strip()

        meta_parts: list[str] = []
        if at:
            meta_parts.append(f"*{at}*")
        if attachments:
            meta_parts.append(f"Attachments: {', '.join(attachments)}")
        if tools:
            meta_parts.append(f"Tools: {', '.join(tools)}")

        body_blocks: list[str] = [role_heading]
        if meta_parts:
            body_blocks.append(" · ".join(meta_parts))
        if content:
            body_blocks.append(content)
        elif not attachments and not tools:
            continue
        sections.append("\n\n".join(body_blocks))

    return "\n\n".join(sections) + "\n"
