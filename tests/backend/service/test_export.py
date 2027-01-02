from __future__ import annotations

import pytest

from syvrio.backend.modules.sessions.export import (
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
