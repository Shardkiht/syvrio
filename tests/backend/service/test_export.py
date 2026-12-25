from __future__ import annotations

from types import SimpleNamespace

import pytest

from syvrio.backend.modules.memory.service.export import format_documents_markdown
from syvrio.backend.modules.sessions.export import (
    format_session_markdown,
    markdown_download_headers,
    safe_markdown_filename,
)

pytestmark = pytest.mark.memory


@pytest.mark.parametrize(
    "stem", ["CON", "con", "Prn", "AUX", "nul", "COM1", "com9", "LPT1", "lpt9"]
)
def test_safe_markdown_filename_prefixes_windows_reserved_names(stem):
    name = safe_markdown_filename(stem)
    assert name == f"_{stem}.md"
    disposition = markdown_download_headers(stem)["Content-Disposition"]
    assert 'filename="_' in disposition and f"{stem}.md" in disposition


@pytest.mark.parametrize("stem", ["CONSOLE", "COM10", "LPT0", "report"])
def test_safe_markdown_filename_keeps_non_reserved_names(stem):
    assert safe_markdown_filename(stem) == f"{stem}.md"


def test_safe_markdown_filename_strips_traversal_and_control_characters():
    assert safe_markdown_filename("../../etc/passwd") == "etcpasswd.md"
    assert safe_markdown_filename("bad\r\nname") == "badname.md"
    disposition = markdown_download_headers("..\\..\\CON")["Content-Disposition"]
    assert ".." not in disposition and "\\" not in disposition and "_CON.md" in disposition


def test_session_markdown_marks_earlier_summaries_without_duplicating_section():
    items = [
        {
            "type": "summary",
            "role": "summary",
            "content": "更早的压缩摘要",
            "at": "2026-01-01T00:00:00+00:00",
        },
        {"type": "message", "role": "user", "content": "你好", "at": "2026-01-01T00:01:00+00:00"},
        {
            "type": "summary",
            "role": "summary",
            "content": "最新摘要",
            "at": "2026-01-01T00:02:00+00:00",
        },
        {
            "type": "assistant",
            "role": "assistant",
            "content": "你好，有什么可以帮你？",
            "at": "2026-01-01T00:03:00+00:00",
        },
    ]
    markdown = format_session_markdown(
        "多轮压缩",
        session_id="s-synthetic",
        started_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:03:00+00:00",
        summary="最新摘要",
        items=items,
    )
    assert markdown.count("## Summary") == 1
    assert "## Summary\n\n最新摘要" in markdown
    assert "### Earlier Summary\n\n*2026-01-01T00:00:00+00:00*\n\n更早的压缩摘要" in markdown
    assert "最新摘要" not in markdown.split("### Earlier Summary")[1]


def test_memory_markdown_keeps_multiline_entries_inside_list_items():
    multiline = SimpleNamespace(
        text="第一行正文\n# 不是标题\n- 不是新列表\n1. 不是有序列表\n> 不是引用\n第二段",
        context=None,
    )
    noted = SimpleNamespace(text="偏好浅烘咖啡", context={"location": "杭州"})
    markdown = format_documents_markdown(
        scope="memories",
        profile_text=None,
        profile_generated_at="",
        topics=[{"topic": "notes", "title": "Notes", "description": ""}],
        entries_by_topic={"notes": [multiline, noted]},
    )
    lines = markdown.splitlines()
    start = lines.index("- 第一行正文")
    assert lines[start + 1 : start + 6] == [
        "  \\# 不是标题",
        "  \\- 不是新列表",
        "  1\\. 不是有序列表",
        "  \\> 不是引用",
        "  第二段",
    ]
    # 备注同样缩进在列表项内，单行条目保持 "- 正文 *(备注)*" 的既有格式。
    assert "- 偏好浅烘咖啡 *(location: 杭州)*" in lines


def test_session_markdown_renders_tool_results_with_escaped_fence():
    content = "before ```inner``` fence after"
    markdown = format_session_markdown(
        "Tool export",
        session_id="s-synthetic",
        started_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:01:00+00:00",
        summary=None,
        items=[
            {
                "type": "message",
                "role": "user",
                "content": "查一下",
                "at": "2026-01-01T00:00:00+00:00",
            },
            {
                "type": "tool",
                "name": "memory_recall",
                "content": content,
                "at": "2026-01-01T00:00:30+00:00",
            },
        ],
    )
    assert "<details>\n<summary>Tool result: memory_recall</summary>" in markdown
    assert "*2026-01-01T00:00:30+00:00*" in markdown
    # 正文含连续 3 个反引号，围栏升级为 4 个以保持结构完整。
    assert f"````\n{content}\n````" in markdown
    assert markdown.rstrip().endswith("</details>")


@pytest.mark.parametrize("field", ["content", "message", "error"])
def test_session_markdown_renders_turn_failed_records(field):
    markdown = format_session_markdown(
        "Failed turn",
        session_id="s-synthetic",
        started_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:01:00+00:00",
        summary=None,
        items=[
            {"type": "turn_failed", field: "Upstream timeout", "at": "2026-01-01T00:01:00+00:00"}
        ],
    )
    assert "### Turn Failed\n\n*2026-01-01T00:01:00+00:00*\n\nUpstream timeout" in markdown
