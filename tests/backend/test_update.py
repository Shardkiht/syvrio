from __future__ import annotations

import hashlib
import subprocess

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


def test_download_rejects_corrupt_wheel(tmp_path):
    asset = {
        "url": "https://files.pythonhosted.org/packages/test.whl",
        "digests": {"sha256": hashlib.sha256(b"expected").hexdigest()},
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"corrupt"))
    with httpx.Client(transport=transport) as client, pytest.raises(ValueError, match="checksum"):
        update._download(client, asset, tmp_path / "test.whl")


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
