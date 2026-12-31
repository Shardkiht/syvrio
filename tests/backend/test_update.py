from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from syvrio.backend.modules.system import update_installer as update

pytestmark = pytest.mark.cli

# 只保留不依赖符号链接特权、不真实执行假解释器的确定性用例：
# Windows 无开发者模式时 symlink 编排用例必然 WinError 1314，
# POSIX shebang 假解释器在 Windows 上可能触发 WSL 弹窗，均已移除。
# 更新编排的交接/排水/确认门禁由 test_software_update.py 覆盖。


@pytest.fixture(autouse=True)
def stub_uv_lookup(monkeypatch):
    """这些用例不依赖宿主装没装 uv；要测「找不到 uv」的用例在用例内自行覆盖。"""
    monkeypatch.setattr(update.shutil, "which", lambda name: f"/usr/bin/{name}")


def wheel(version: str, requires_python: str | None = None) -> dict:
    return {"filename": f"syvrio-{version}-py3-none-any.whl", "requires_python": requires_python}


def test_update_channels_ignore_yanked_and_source_releases():
    releases = {v: [wheel(v)] for v in ("0.5.2rc1", "0.5.2", "0.5.3", "0.5.4rc10")}
    releases["0.5.3"][0]["yanked"] = True
    releases["0.6.0"] = [{"filename": "syvrio-0.6.0.tar.gz"}]
    assert update.select_release(releases, "0.5.2rc1", "stable")[0] == "0.5.2"
    assert update.select_release(releases, "0.5.2", "stable") is None


def test_update_rejects_removed_channel(tmp_path):
    cfg = tmp_path / "service.toml"
    cfg.write_text('[update]\nservice = "syvrio-web.service"\nchannel = "evo"\n', encoding="utf-8")
    with pytest.raises(update.UpdateError, match="stable PyPI channel"):
        update.config_options(cfg)
    with pytest.raises(update.UpdateError, match="stable PyPI channel"):
        update.select_release({}, "0.5.2", "evo")


def test_download_rejects_corrupt_wheel(tmp_path):
    asset = {
        "url": "https://files.pythonhosted.org/packages/test.whl",
        "digests": {"sha256": hashlib.sha256(b"expected").hexdigest()},
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"corrupt"))
    with httpx.Client(transport=transport) as client, pytest.raises(ValueError, match="checksum"):
        update._download(client, asset, tmp_path / "test.whl")


def test_probe_reads_running_python_version(tmp_path):
    assert update._probe(Path(sys.executable)) == sys.version_info[:3]
    assert update._probe(tmp_path / "missing-python") is None


def test_interpreter_missing_fails_fast_without_subprocess_work(tmp_path, monkeypatch):
    monkeypatch.setattr(update.sys, "prefix", str(tmp_path / "venv"))
    monkeypatch.setattr(update.sys, "base_prefix", str(tmp_path / "base"))
    # venv 内解释器指向 venv 自身（parents 含 prefix），不得作为新基础环境。
    monkeypatch.setattr(update.sys, "executable", str(tmp_path / "venv" / "bin" / "python"))
    calls = []
    monkeypatch.setattr(update, "_run", lambda *args, **kwargs: calls.append(args) or "")
    with pytest.raises(update.UpdateError) as raised:
        update._interpreter(None, ">=3.12")
    assert raised.value.stage == "interpreter"
    assert "python = " in str(raised.value)
    assert calls == []


def test_satisfies_handles_common_requires_python_ranges():
    assert update._satisfies((3, 13, 5), ">=3.12")
    assert not update._satisfies((3, 13, 5), ">=3.14")
    assert update._satisfies((3, 12, 0), "==3.12.*")
    assert not update._satisfies((3, 13, 0), "==3.12.*")
    assert not update._satisfies((3, 13, 0), "!=3.13")
    assert update._satisfies((3, 12, 1), ">=3.12,<3.13")
    assert not update._satisfies((3, 13, 0), ">=3.12,<3.13")
    assert update._satisfies((3, 13, 5), "~=3.12")
    assert not update._satisfies((3, 13, 5), "~=3.12.2")
    with pytest.raises(update.UpdateError, match="Invalid Requires-Python"):
        update._satisfies((3, 13, 5), ">=wrong")
    # 边界与空格：不得错误拒绝合法版本。
    assert update._satisfies((3, 12, 1), ">3.12")
    assert not update._satisfies((3, 12, 0), ">3.12")
    assert not update._satisfies((3, 12, 5), "!=3.12.*")
    assert update._satisfies((3, 99, 0), ">=3.12")
    assert update._satisfies((3, 13, 5), ">= 3.12")


def test_install_builds_venv_from_explicit_local_interpreter(tmp_path, monkeypatch):
    local = tmp_path / "local"
    local.mkdir()
    interpreter = local / "python3.13"
    interpreter.touch()
    monkeypatch.setattr(update, "_interpreter", lambda python, spec: str(interpreter))
    monkeypatch.setattr(update, "_download", lambda client, wheel, target, on_progress: None)
    calls: list[tuple[tuple, dict]] = []

    def run(*args, **kwargs):
        calls.append((args, kwargs))
        return "Syvrio 0.5.4" if args[-1] == "--version" else ""

    monkeypatch.setattr(update, "_run", run)
    executable = update._install(httpx.Client(), tmp_path, "0.5.4", wheel("0.5.4", ">=3.12"), None)
    venv_args, venv_kwargs = next(item for item in calls if item[0][:2] == ("uv", "venv"))
    # 实际传给 uv 的参数：显式本地解释器路径 + 禁止自动下载（flag 与环境变量双保险）。
    assert venv_args[:4] == ("uv", "venv", "--no-python-downloads", "--python")
    assert venv_args[4] == str(interpreter)
    assert Path(venv_args[5]).is_absolute()
    assert venv_kwargs["env"] == {"UV_PYTHON_DOWNLOADS": "never"}
    pip_args, pip_kwargs = next(item for item in calls if item[0][:3] == ("uv", "pip", "install"))
    assert pip_args[3:5] == ("--python", str(Path(venv_args[5]) / "bin" / "python"))
    assert pip_kwargs["env"] == {"UV_PYTHON_DOWNLOADS": "never"}
    assert executable == Path(venv_args[5]) / "bin" / "syvrio"


@pytest.mark.parametrize("stage,command", [("venv", ("uv", "venv")), ("install", ("uv", "pip"))])
def test_install_failure_cleans_up(tmp_path, monkeypatch, stage, command):
    """venv 超时与依赖安装失败都必须清理半成品目录，并保留阶段与原因。"""
    monkeypatch.setattr(update, "_interpreter", lambda python, spec: "/usr/bin/python3.13")
    monkeypatch.setattr(update, "_download", lambda client, wheel, target, on_progress: None)

    def run(*args, **kwargs):
        if args[: len(command)] == command:
            if stage == "venv":
                raise subprocess.TimeoutExpired(args[0], kwargs.get("timeout", 120))
            raise subprocess.CalledProcessError(1, args, stderr="No solution found")
        return ""

    monkeypatch.setattr(update, "_run", run)
    with pytest.raises(update.UpdateError) as raised:
        update._install(httpx.Client(), tmp_path, "0.5.4", wheel("0.5.4"))
    assert raised.value.stage == stage
    assert ("timed out" if stage == "venv" else "No solution found") in str(raised.value)
    assert list((tmp_path / "versions").iterdir()) == []


def test_install_verify_timeout_cleans_up(tmp_path, monkeypatch):
    # verify 阶段的 TimeoutExpired 不得落进 CalledProcessError 分支（否则丢阶段与超时信息）。
    monkeypatch.setattr(update, "_interpreter", lambda python, spec: "/usr/bin/python3.13")
    monkeypatch.setattr(update, "_download", lambda client, wheel, target, on_progress: None)

    def run(*args, **kwargs):
        if args[:2] == ("uv", "venv") or args[:3] == ("uv", "pip", "install"):
            return ""
        if args[-1] == "--version":
            raise subprocess.TimeoutExpired(args[0], kwargs.get("timeout", 120))
        return ""

    monkeypatch.setattr(update, "_run", run)
    with pytest.raises(update.UpdateError) as raised:
        update._install(httpx.Client(), tmp_path, "0.5.4", wheel("0.5.4"))
    assert raised.value.stage == "verify"
    assert "timed out after 120 s" in str(raised.value)
    assert list((tmp_path / "versions").iterdir()) == []


# --- 健康检查：慢启动不得误判，超时必须返回失败。 ---


def test_healthy_tolerates_slow_startup(monkeypatch):
    attempts = []
    monkeypatch.setattr(update.time, "sleep", lambda seconds: None)

    def handler(request):
        attempts.append(request.url.path)
        if len(attempts) < 3:
            raise httpx.ConnectError("not listening yet", request=request)
        return httpx.Response(200, json={"status": "ok", "version": "0.5.4", "static_ready": True})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert update._healthy(client, "http://127.0.0.1:8746/api/health", "0.5.4", seconds=10)
    assert len(attempts) == 3


def test_healthy_fails_after_deadline(monkeypatch):
    attempts = []

    def handler(request):
        attempts.append(request.url.path)
        return httpx.Response(503, json={"status": "starting"})

    monkeypatch.setattr(update.time, "sleep", lambda seconds: None)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert not update._healthy(client, "http://127.0.0.1:8746/api/health", "0.5.4", seconds=1)
    assert len(attempts) > 1


def test_install_requires_uv_before_downloading(tmp_path, monkeypatch):
    """uv 不在 PATH 上时必须立刻失败，且不能开始建目录或下载。"""
    monkeypatch.setattr(update.shutil, "which", lambda name: None)
    calls: list[tuple] = []

    def run(*args, **kwargs):
        calls.append(args)
        return ""

    monkeypatch.setattr(update, "_run", run)
    monkeypatch.setattr(update, "_download", lambda *args, **kwargs: None)
    with pytest.raises(update.UpdateError) as raised:
        update._install(httpx.Client(), tmp_path, "0.5.4", wheel("0.5.4"))

    assert raised.value.stage == "uv"
    # 报错要能直接指导操作：说明 PATH 与配置键两种解法。
    assert "PATH" in str(raised.value) and "uv = " in str(raised.value)
    assert calls == []
    assert not (tmp_path / "versions").exists()


def test_install_uses_configured_uv_path(tmp_path, monkeypatch):
    """配置里给出绝对路径时，两个 uv 步骤都用它，不依赖调用者 PATH。"""
    monkeypatch.setattr(update.shutil, "which", lambda name: None)
    local = tmp_path / "local"
    local.mkdir()
    uv = local / "uv"
    uv.write_text("", encoding="utf-8")
    uv.chmod(0o755)
    monkeypatch.setattr(update, "_interpreter", lambda python, spec: "/usr/bin/python3.13")
    monkeypatch.setattr(update, "_download", lambda client, wheel, target, on_progress: None)
    calls: list[tuple] = []

    def run(*args, **kwargs):
        calls.append(args)
        return "Syvrio 0.5.4" if args[-1] == "--version" else ""

    monkeypatch.setattr(update, "_run", run)
    update._install(httpx.Client(), tmp_path, "0.5.4", wheel("0.5.4"), None, str(uv))

    assert calls[0][:2] == (str(uv), "venv")
    assert calls[1][:3] == (str(uv), "pip", "install")


def test_install_reports_unusable_configured_uv(tmp_path, monkeypatch):
    monkeypatch.setattr(update.shutil, "which", lambda name: None)
    with pytest.raises(update.UpdateError) as raised:
        update._install(
            httpx.Client(), tmp_path, "0.5.4", wheel("0.5.4"), None, str(tmp_path / "absent")
        )

    assert raised.value.stage == "uv"
    assert "missing or not executable" in str(raised.value)
    assert not (tmp_path / "versions").exists()
