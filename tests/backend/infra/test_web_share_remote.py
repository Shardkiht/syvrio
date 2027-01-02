"""ngrok 远程访问选项、线路探针与 HTTP 设置接口测试（全程离线）。"""

from __future__ import annotations

import pytest

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.config import (
    WebShareConfig,
    load_config,
)
from syvrio.backend.infra.persistence.settings import write_setting
from syvrio.backend.modules.system import (
    configure_web_share,
    effective_ms,
    update_web_share_route,
)

pytestmark = pytest.mark.config


def _entry(tmp_path):
    entry = tmp_path / "service.toml"
    vault = tmp_path / "vault"
    entry.write_text(f'vault = "{vault.as_posix()}"\n', encoding="utf-8")
    return entry, vault


def test_configure_web_share_preserves_route_preferences(tmp_path):
    entry, vault = _entry(tmp_path)
    paths = SyvrioPaths(vault, tmp_path / "runtime", entry)
    write_setting(
        paths,
        "web_share",
        {
            "domain": "demo.example",
            "github_user_id": "123",
            "auto_route": True,
            "preferred_route": "jp",
        },
    )
    config = load_config(entry)
    result = configure_web_share(config, entry, "new.example", "456", save=True)
    assert result["domain"] == "new.example" and result["github_user_id"] == "456"
    assert result["auto_route"] is True and result["preferred_route"] == "jp"
    assert load_config(entry).web_share == WebShareConfig("new.example", "456", True, "jp")


def test_update_web_share_route_requires_local_share_config(tmp_path):
    entry, _ = _entry(tmp_path)
    config = load_config(entry)
    # 未在本地完成 domain/github_user_id 配置前，禁止开启或写入线路偏好。
    with pytest.raises(ValueError, match="syvrio web share"):
        update_web_share_route(config, entry, auto_route=True, preferred_route="jp")
    assert load_config(entry).web_share == WebShareConfig("", "", False, "")

    configure_web_share(config, entry, "demo.example", "123", save=True)
    share = update_web_share_route(config, entry, auto_route=True, preferred_route=" JP ")
    assert share.auto_route is True and share.preferred_route == "jp"
    assert load_config(entry).web_share == WebShareConfig("demo.example", "123", True, "jp")

    with pytest.raises(ValueError):
        update_web_share_route(config, entry, preferred_route="xx")
    assert load_config(entry).web_share.preferred_route == "jp"

    cleared = update_web_share_route(config, entry, preferred_route="")
    assert cleared.preferred_route == "" and cleared.auto_route is True
    assert load_config(entry).web_share == WebShareConfig("demo.example", "123", True, "")

    toggled = update_web_share_route(config, entry, auto_route=False)
    assert toggled.auto_route is False and toggled.preferred_route == ""


def test_detect_ngrok_environment(monkeypatch, tmp_path):
    from syvrio.backend.modules.system import detect_ngrok_environment

    cfg = tmp_path / "ngrok.yml"
    cfg.write_text('version: "3"\nagent:\n  authtoken: demo-secret-token\n', encoding="utf-8")
    monkeypatch.setenv("NGROK_CONFIG", str(cfg))
    monkeypatch.delenv("NGROK_AUTHTOKEN", raising=False)
    monkeypatch.setattr(
        "syvrio.backend.modules.system.web_share.shutil.which", lambda _: "/bin/ngrok"
    )
    env = detect_ngrok_environment()
    assert env == {"ngrok_installed": True, "ngrok_token_configured": True}

    cfg.write_text('version: "3"\n', encoding="utf-8")
    monkeypatch.setattr("syvrio.backend.modules.system.web_share.shutil.which", lambda _: None)
    assert detect_ngrok_environment() == {"ngrok_installed": False, "ngrok_token_configured": False}


def test_effective_ms_penalizes_failure_rate():
    assert effective_ms(None, 0.0) is None
    assert effective_ms(100.0, 1.0) is None
    assert effective_ms(100.0, 0.0) == 100.0
    assert effective_ms(100.0, 0.5) == 200.0
    # 失败率接近 1 时按 0.2 分母封顶惩罚倍数。
    assert effective_ms(90.0, 0.99) == 450.0
