"""使用纯函数和独立的 hosts 文件测试本地域名映射。"""

from __future__ import annotations

import pytest

from syvrio.backend.infra.system.hosts import (
    ensure_hosts_mapping,
    normalize_domain,
    remove_hosts_mapping,
)

pytestmark = pytest.mark.web


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "http://syvrio.local",
        "syvrio.local:8746",
        "syvrio.local/path",
        "*.local",
        "127.0.0.1",
        "localhost",
        "-bad.local",
        "a" * 300,
    ],
)
def test_normalize_domain_rejects_ambiguous_or_unsafe_values(value):
    with pytest.raises(ValueError):
        normalize_domain(value)


def test_ensure_mapping_is_idempotent_and_backed_up(tmp_path):
    hosts = tmp_path / "hosts"
    hosts.write_bytes(b"127.0.0.1\tlocalhost\n# existing comment\n")

    first = ensure_hosts_mapping("syvrio.local", path=hosts)
    assert first.changed is True
    assert first.backup is not None
    assert first.backup.read_bytes() == b"127.0.0.1\tlocalhost\n# existing comment\n"
    assert "127.0.0.1\tsyvrio.local" in hosts.read_text(encoding="utf-8")
    assert "# existing comment" in hosts.read_text(encoding="utf-8")

    second = ensure_hosts_mapping("syvrio.local", path=hosts)
    assert second.changed is False
    assert hosts.read_text(encoding="utf-8").count("syvrio.local") == 1


def test_conflicting_mapping_is_never_overwritten(tmp_path):
    hosts = tmp_path / "hosts"
    hosts.write_text("192.168.1.9\tsyvrio.local\n", encoding="utf-8")
    result = ensure_hosts_mapping("syvrio.local", path=hosts)
    assert result.changed is False
    assert "resolve" in result.message
    assert hosts.read_text(encoding="utf-8") == "192.168.1.9\tsyvrio.local\n"


def test_mapping_can_be_removed_without_touching_other_entries(tmp_path):
    hosts = tmp_path / "hosts"
    hosts.write_bytes(b"127.0.0.1\tlocalhost\r\n127.0.0.1\tsyvrio.local\r\n")
    result = remove_hosts_mapping("syvrio.local", path=hosts)
    assert result.changed is True
    assert hosts.read_bytes() == b"127.0.0.1\tlocalhost\r\n"
    assert remove_hosts_mapping("syvrio.local", path=hosts).changed is False


def test_remove_keeps_other_hostnames_comment_and_line_ending(tmp_path):
    hosts = tmp_path / "hosts"
    hosts.write_bytes(b"127.0.0.1 localhost syvrio.local # local names\r\n10.0.0.2 other.local\n")
    result = remove_hosts_mapping("syvrio.local", path=hosts)
    assert result.changed is True
    assert hosts.read_bytes() == (b"127.0.0.1 localhost # local names\r\n10.0.0.2 other.local\n")
    assert remove_hosts_mapping("syvrio.local", path=hosts).changed is False
