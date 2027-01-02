from __future__ import annotations

import sys

import pytest
from typer.testing import CliRunner

from syvrio.cli.commands import app

pytestmark = pytest.mark.cli

runner = CliRunner()


@pytest.fixture(autouse=True)
def resident_transport(monkeypatch):
    """使用进程内的模型测试数据，检验相同的认证 HTTP 路由。"""
    from contextlib import ExitStack

    from fastapi.testclient import TestClient

    from syvrio.backend.composition.entry import create_api_channel as WebBackend
    from syvrio.backend.entries.local.client import ResidentClient
    from syvrio.backend.modules.memory import get_service
    from tests.support.resident_api import create_app

    with ExitStack() as instances:
        clients = {}

        class LocalClient(ResidentClient):
            def __init__(self, config):
                service = get_service(config)
                api = create_app(WebBackend(service=service), resident_token="fixture")
                self.transport = instances.enter_context(
                    TestClient(api, base_url="http://localhost")
                )
                self.transport.headers.update(
                    {"X-Syvrio-Token": "fixture", "X-Syvrio-View": "cli-test"}
                )

            def request(self, method, path, **kwargs):
                response = self.transport.request(method, path, **kwargs)
                self._check(response)
                return response.json() if response.content else None

            def request_text(self, method, path, **kwargs):
                response = self.transport.request(method, path, **kwargs)
                self._check(response)
                return response.text

        def use(config):
            if config not in clients:
                clients[config] = LocalClient(config)
            return clients[config]

        monkeypatch.setattr("syvrio.cli.commands._service", use)
        yield


def invoke(args):
    return runner.invoke(app, args)


def test_only_initialization_and_offline_verification_accept_a_vault_path():
    from typer.main import get_command

    commands = get_command(app).commands
    assert {
        name
        for name, cmd in commands.items()
        if any("--vault" in param.opts for param in cmd.params)
    } == {"init", "verify-attachments"}


def test_resident_dream_rejects_legacy_operations_and_budget_overrides(monkeypatch):
    from syvrio.backend.modules.memory import BackgroundMemory
    from syvrio.cli.commands import _service

    monkeypatch.setattr(BackgroundMemory, "start", lambda self: None)
    api = _service(None).transport
    for operation in ("dream_status", "cancel_dream"):
        assert api.post(f"/api/resident/{operation}", json={}).status_code == 404
    overridden = api.post("/api/resident/dream", json={"max_requests": 1})
    assert overridden.status_code == 422
    for action in ("resume", "cancel", "1", None):
        invalid = api.post("/api/resident/dream", json={"action": action}).json()
        assert invalid["status"] == "unknown"
    status = api.post("/api/resident/dream", json={"action": "status"}).json()
    assert status["data"]["state"] == "idle"


def test_init_uses_existing_vault_and_refuses_to_replace_it(tmp_path):
    import tomllib

    config = tmp_path / "syvrio.toml"
    old_vault = tmp_path / "old-vault"
    new_vault = tmp_path / "new-vault"
    assert invoke(["init", "--vault", str(old_vault), "--config", str(config)]).exit_code == 0

    assert invoke(["init", "--config", str(config)]).exit_code == 0
    before = config.read_bytes()
    result = invoke(["init", "--vault", str(new_vault), "--config", str(config), "--force"])
    assert result.exit_code != 0 and "已配置 Vault" in result.output
    assert not new_vault.exists()
    assert config.read_bytes() == before

    data = tomllib.loads(config.read_text(encoding="utf-8"))
    assert data["vault"] == old_vault.as_posix()


def test_init_pins_default_vault_in_an_existing_configuration(tmp_path, monkeypatch):
    import tomllib

    config = tmp_path / "settings.toml"
    config.write_text("[backup]\nenabled = false\n", encoding="utf-8")
    vault = tmp_path / "selected"
    monkeypatch.setenv("SYVRIO_VAULT", str(vault))
    result = invoke(["init", "--config", str(config)])
    assert result.exit_code == 0, result.output
    saved = tomllib.loads(config.read_text(encoding="utf-8"))
    assert saved["vault"] == vault.as_posix() and saved["backup"]["enabled"] is False
    monkeypatch.setenv("SYVRIO_VAULT", str(tmp_path / "unused"))
    assert invoke(["init", "--config", str(config)]).exit_code == 0
    assert not (tmp_path / "unused").exists()


def test_explicit_notes_are_not_deduplicated_by_text(tmp_path):
    config = tmp_path / "syvrio.toml"
    vault = tmp_path / "vault"
    invoke(["init", "--vault", str(vault), "--config", str(config)])
    first = invoke(["note", "同一条事实", "--config", str(config)])
    assert first.exit_code == 0
    second = invoke(["note", "同一条事实", "--config", str(config)])
    assert second.exit_code == 0, second.output
    assert "已记录" in second.output


def test_explicit_memorize_works_without_model_key(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    config = tmp_path / "syvrio.toml"
    vault = tmp_path / "vault"
    invoke(["init", "--vault", str(vault), "--config", str(config)])

    result = invoke(["memorize", "一段对话", "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert "已记录" in result.output


def test_import_checks_all_upload_records_before_mutation(monkeypatch):
    from syvrio.backend.modules.memory import MemoryUseCases
    from syvrio.cli.commands import _service

    called = []
    monkeypatch.setattr(
        MemoryUseCases, "import_documents", lambda *args, **kwargs: called.append(True)
    )
    api = _service(None).transport
    records = b'{"name":"first.txt","content":"b2s="}\n{"private-fixture":"private-value"}\n'
    response = api.post("/api/resident/import-documents?apply=true", content=records)
    assert response.status_code == 422
    assert "private-" not in response.text
    assert not called


@pytest.mark.parametrize("suffix", [".md", ".txt", ".jsonl"])
def test_import_dry_run_then_apply(tmp_path, monkeypatch, suffix):
    from syvrio.backend.modules.memory import Candidate, ExtractionResult
    from syvrio.backend.modules.memory.service import core as service_module

    class FakeImportExtractor:
        def __init__(self, config, topics=None):
            self.topics = topics or []

        def extract(self, text, evidence):
            assert "memories" in evidence
            return ExtractionResult(
                memories=[Candidate(text="咖啡偏好清淡风味", topic="preferences")]
            )

    monkeypatch.setattr(service_module, "ImportExtractor", FakeImportExtractor)
    config = tmp_path / "syvrio.toml"
    vault = tmp_path / "vault"
    invoke(["init", "--vault", str(vault), "--config", str(config)])
    source = tmp_path / ("notes" + suffix)
    source.write_text("# 档案\n\n- 咖啡偏好清淡风味。\n", encoding="utf-8")

    result = invoke(["import", str(source), "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert "dry-run" in result.output
    assert "直写 1" in result.output
    from syvrio.backend.modules.memory.repo.store import MemoryStore

    assert not MemoryStore(vault).entries("preferences")

    result = invoke(["import", str(source), "--apply", "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert "已写入" in result.output
    assert len(MemoryStore(vault).entries("preferences")) == 1


def test_cli_correct_and_forget(tmp_path):
    from syvrio.backend.infra.config import Config, LLMConfig, write_config
    from syvrio.backend.modules.memory import MemoryService

    vault = tmp_path / "vault"
    config = Config(vault=vault, llm=LLMConfig())
    path = tmp_path / "settings.toml"
    write_config(path, config)
    service = MemoryService(config)
    service.initialize_files()
    entry = service.note("旧表述：住在城西", topic="housing")

    result = invoke(
        ["correct", entry.id, "新表述：住在滨江", "--topic", "housing", "--config", str(path)]
    )
    assert result.exit_code == 0, result.output
    assert "已更正" in result.output
    current = service.store.find(entry.id)
    assert current.status == "active" and current.text == "新表述：住在滨江"
    assert [row["text"] for row in service.store.version_history(entry.id)] == [
        entry.text,
        current.text,
    ]

    active = service.store.entries(topic="housing")
    assert len(active) == 1
    result = invoke(["deprecate", active[0].id, "--config", str(path)])
    assert result.exit_code == 0, result.output
    assert "已弃用" in result.output
    assert service.store.entries(topic="housing") == []
    assert service.store.find(active[0].id).status == "deprecated"


def test_cli_correct_rejects_inactive_entry(tmp_path):
    from syvrio.backend.infra.config import Config, LLMConfig, write_config
    from syvrio.backend.modules.memory import MemoryService

    vault = tmp_path / "vault"
    config = Config(vault=vault, llm=LLMConfig())
    path = tmp_path / "settings.toml"
    write_config(path, config)
    service = MemoryService(config)
    service.initialize_files()
    entry = service.note("一条记录", topic="misc")
    service.deprecate(entry.id)

    result = invoke(
        ["correct", entry.id, "试图更正已弃用的记忆", "--topic", "misc", "--config", str(path)]
    )
    assert result.exit_code == 1
    assert "active memory" in result.output


@pytest.mark.skipif(sys.platform != "win32", reason="Windows redirected stream encoding")
def test_cli_help_with_western_pipe_encoding():
    import os
    import subprocess

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "cp1252:strict"
    result = subprocess.run(
        [sys.executable, "-m", "syvrio.cli", "--help"],
        capture_output=True,
        env=env,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert "Usage:" in result.stdout.decode("utf-8")
    assert "记忆" in result.stdout.decode("utf-8")


def _update_home(tmp_path, monkeypatch, **config):
    from syvrio.backend.infra.persistence import paths

    directory = tmp_path / "data" / "update"
    directory.mkdir(parents=True)
    lines = ["[update]", *(f'{key} = "{value}"' for key, value in config.items())]
    (tmp_path / "service.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(paths, "update_root", lambda: directory)
    return directory


def test_update_missing_executable_is_not_reported_as_missing_config(tmp_path, monkeypatch):
    """uv 等可执行文件缺失属于更新失败，不能被翻译成「配置缺失」。"""
    from syvrio.backend.modules import system as update_module

    _update_home(tmp_path, monkeypatch, channel="stable", service="syvrio-web.service")

    def missing(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "uv")

    monkeypatch.setattr(update_module, "update", missing)
    result = invoke(["update"])

    assert result.exit_code == 1
    text = result.output + result.stderr
    assert "服务配置文件缺失" not in text
    assert "更新失败" in text and "uv" in text


def test_update_failure_reaches_diagnostics(tmp_path, monkeypatch):
    """fail() 把异常换成 typer.Exit 后原始原因会丢，失败必须在退出前先落诊断事件。"""
    from syvrio.backend.modules import system as update_module
    from syvrio.cli import commands as cli_module

    _update_home(tmp_path, monkeypatch, channel="stable", service="syvrio-web.service")
    recorded: list[tuple[str, object]] = []
    monkeypatch.setattr(
        cli_module,
        "record_event",
        lambda event, error=None, **state: recorded.append((event, error)),
    )

    def broken(*args, **kwargs):
        raise update_module.UpdateError("uv", "uv not found on PATH")

    monkeypatch.setattr(update_module, "update", broken)
    result = invoke(["update"])

    assert result.exit_code == 1
    assert [event for event, _ in recorded] == ["update.failed"]
    assert isinstance(recorded[0][1], update_module.UpdateError)


def test_update_verify_install_checks_bundled_web_assets(tmp_path, monkeypatch):
    from syvrio import __version__
    from syvrio.clients.web.assets import WebAssets

    # 即使环境设置了 SYVRIO_WEB_STATIC，--verify-install 也必须校验安装包内置目录。
    external = tmp_path / "external"
    external.mkdir()
    (external / "index.html").write_text("<html></html>", encoding="utf-8")
    monkeypatch.setenv("SYVRIO_WEB_STATIC", str(external))

    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(WebAssets, "bundled", classmethod(lambda cls: cls(empty)))
    missing = invoke(["update", "--verify-install"])
    assert missing.exit_code == 1
    assert "index.html" in missing.output

    bundled = tmp_path / "bundled"
    bundled.mkdir()
    (bundled / "index.html").write_text("<html></html>", encoding="utf-8")
    monkeypatch.setattr(WebAssets, "bundled", classmethod(lambda cls: cls(bundled)))
    ok = invoke(["update", "--verify-install"])
    assert ok.exit_code == 0
    assert ok.stdout.strip() == f"Syvrio {__version__}"
