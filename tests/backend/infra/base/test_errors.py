"""异常类型约定：所有主动报告的失败均属于 SyvrioError。

CLI 边界层捕获 SyvrioError 并转换为用户可读的消息，其他异常由 except Exception 兜底。
多重继承保留旧的 except ValueError 和 except RuntimeError 处理方式，
同时允许统一按新基类捕获。
"""

from __future__ import annotations

import click
import pytest
import typer

from syvrio.backend.infra.base.errors import SyvrioError
from syvrio.backend.infra.config import ConfigError
from syvrio.backend.infra.llm.client import ChatModelError
from syvrio.backend.infra.persistence.database import DatabaseError
from syvrio.backend.infra.persistence.documents import DocumentError
from syvrio.backend.modules.memory import ExtractorError
from syvrio.backend.modules.search.models import ProviderError
from syvrio.backend.modules.system.update_installer import UpdateError
from syvrio.clients import ui

pytestmark = pytest.mark.config

CASES = [
    (ConfigError, ValueError),
    (ChatModelError, RuntimeError),
    (DocumentError, ValueError),
    (ExtractorError, RuntimeError),
    (DatabaseError, ValueError),
    (UpdateError, ValueError),
    (ProviderError, Exception),
]


@pytest.mark.parametrize(("error_type", "legacy"), CASES)
def test_custom_errors_inherit_syvrio_and_legacy_base(error_type, legacy):
    assert issubclass(error_type, SyvrioError)
    assert issubclass(error_type, legacy)


def test_fail_records_cli_failed_with_command_before_exit(tmp_path, monkeypatch):
    """fail() 会将异常转换为 typer.Exit，必须在转换前记录原始原因及出错命令。
    过去缺少该记录，曾导致误判更新失败原因。
    """
    from syvrio.backend.infra.observability import diagnostics

    monkeypatch.setattr(diagnostics, "_path", None)
    diagnostics.stop_diagnostics()
    path = diagnostics.start_diagnostics(tmp_path / "syvrio.log")
    assert path is not None

    @click.command(name="fake-cmd")
    @click.pass_context
    def _boom(ctx):
        try:
            raise UpdateError("uv", "uv not found on PATH")
        except UpdateError as exc:
            ui.fail(f"更新失败：{exc}", exc=exc)

    try:
        _boom.main(args=[], standalone_mode=False)
    except typer.Exit:
        pass
    diagnostics.stop_diagnostics()

    import json

    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    failed = [event for event in events if event["event"] == "cli.failed"]
    assert len(failed) == 1
    assert "uv not found on PATH" in failed[0]["traceback"]
    assert failed[0]["state"]["command"] == "fake-cmd"
