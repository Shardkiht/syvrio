"""ngrok 远程访问选项、线路探针与 HTTP 设置接口测试（全程离线）。"""

from __future__ import annotations

import asyncio
import socket
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

import syvrio.backend.modules.system.ngrok_probe as ngrok_probe
from syvrio.backend.composition.entry import create_api_channel as WebBackend
from syvrio.backend.entries.http.models import RemoteSettingsResponse
from syvrio.backend.entries.local import contracts
from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.config import (
    ChatConfig,
    Config,
    LLMConfig,
    RetrievalConfig,
    SearchConfig,
    WebShareConfig,
    load_config,
)
from syvrio.backend.infra.persistence.settings import write_setting
from syvrio.backend.modules.memory import MemoryService
from syvrio.backend.modules.system import (
    DEFAULT_NGROK_ROUTE,
    DEFAULT_NGROK_ROUTE_KEY,
    NGROK_ROUTE_CANDIDATES,
    NGROK_ROUTE_URLS,
    configure_web_share,
    effective_ms,
    normalize_route_key,
    probe_candidates,
    route_key_for_url,
    route_url_for_key,
    score_candidate,
    update_web_share_route,
)
from tests.support.resident_api import create_app

pytestmark = pytest.mark.config


def _entry(tmp_path):
    entry = tmp_path / "service.toml"
    vault = tmp_path / "vault"
    entry.write_text(f'vault = "{vault.as_posix()}"\n', encoding="utf-8")
    return entry, vault


def test_web_share_config_defaults_and_legacy_db_compat(tmp_path):
    entry, vault = _entry(tmp_path)
    # 位置参数构造保持兼容：前两位仍是 domain 与 github_user_id。
    assert WebShareConfig("demo.example", "123") == WebShareConfig(
        domain="demo.example", github_user_id="123", auto_route=False, preferred_route=""
    )
    paths = SyvrioPaths(vault, tmp_path / "runtime", entry)
    # 模拟旧库：只有旧字段，没有 auto_route / preferred_route。
    write_setting(paths, "web_share", {"domain": "demo.example", "github_user_id": "123"})
    loaded = load_config(entry)
    assert loaded.web_share == WebShareConfig("demo.example", "123")
    assert loaded.web_share.auto_route is False
    assert loaded.web_share.preferred_route == ""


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


def test_route_catalog_and_normalization_helpers():
    assert DEFAULT_NGROK_ROUTE_KEY == "ap"
    assert NGROK_ROUTE_URLS == dict(NGROK_ROUTE_CANDIDATES)
    assert [key for key, _ in NGROK_ROUTE_CANDIDATES] == [
        "ap",
        "jp",
        "au",
        "in",
        "us-cal-1",
        "us",
        "eu",
        "sa",
    ]
    assert normalize_route_key(None) == ""
    assert normalize_route_key("") == ""
    assert normalize_route_key("  jP ") == "jp"
    with pytest.raises(ValueError):
        normalize_route_key("xx")
    assert route_key_for_url("connect.au.ngrok-agent.com:443") == "au"
    assert route_key_for_url("https://connect.ap.ngrok-agent.com:443") == ""
    assert route_key_for_url(None) == ""
    assert route_url_for_key("jp") == "connect.jp.ngrok-agent.com:443"
    assert route_url_for_key("") == DEFAULT_NGROK_ROUTE
    assert route_url_for_key(None) == DEFAULT_NGROK_ROUTE


def test_contracts_reexport_route_helpers():
    for name in (
        "NGROK_ROUTE_CANDIDATES",
        "NGROK_ROUTE_URLS",
        "DEFAULT_NGROK_ROUTE_KEY",
        "DEFAULT_NGROK_ROUTE",
        "normalize_route_key",
        "route_key_for_url",
        "route_url_for_key",
        "update_web_share_route",
        "effective_ms",
        "score_candidate",
        "probe_candidates",
        "probe_public_health",
    ):
        assert name in contracts.__all__
        assert getattr(contracts, name) is not None
    assert contracts.probe_candidates is probe_candidates
    assert contracts.score_candidate is score_candidate


def test_effective_ms_penalizes_failure_rate():
    assert effective_ms(None, 0.0) is None
    assert effective_ms(100.0, 1.0) is None
    assert effective_ms(100.0, 0.0) == 100.0
    assert effective_ms(100.0, 0.5) == 200.0
    # 失败率接近 1 时按 0.2 分母封顶惩罚倍数。
    assert effective_ms(90.0, 0.99) == 450.0


async def test_score_candidate_measures_tcp_tls_handshakes(monkeypatch):
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(host, port, *, family, type):
        assert (host, port) == ("connect.ap.ngrok-agent.com", 443)
        assert family == socket.AF_INET and type == socket.SOCK_STREAM

        def addr(ip):
            return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))

        # 重复与超出 max_ips 的地址应被去重、排序并截断。
        return [addr("10.0.0.2"), addr("10.0.0.1"), addr("10.0.0.1"), addr("10.0.0.3")]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(ngrok_probe, "_probe_ssl_context", lambda: object())
    closed = []

    class Writer:
        def close(self):
            closed.append(True)

        async def wait_closed(self):
            return None

    calls = []

    async def fake_open_connection(ip, port, *, ssl, server_hostname):
        calls.append((ip, port, server_hostname))
        if ip == "10.0.0.1":
            await asyncio.sleep(0.02)
            return object(), Writer()
        raise OSError("connection refused")

    monkeypatch.setattr(ngrok_probe.asyncio, "open_connection", fake_open_connection)
    result = await ngrok_probe.score_candidate(
        "ap",
        "connect.ap.ngrok-agent.com:443",
        attempts_per_ip=2,
        max_ips=2,
        timeout=1.0,
        stall_seconds=0.01,
    )
    assert set(calls) == {
        ("10.0.0.1", 443, "connect.ap.ngrok-agent.com"),
        ("10.0.0.2", 443, "connect.ap.ngrok-agent.com"),
    }
    assert len(calls) == 4 and len(closed) == 2
    assert result["reachable"] is True
    assert result["p50_ms"] is not None and result["p50_ms"] > 10
    assert result["p90_ms"] is not None
    assert result["effective_ms"] == effective_ms(result["p50_ms"], 0.5)
    assert result["failure_rate"] == 0.5
    assert result["stall_rate"] == 0.5
    assert result["penalized_until"] is None and result["error"] == ""


async def test_score_candidate_reports_dns_failure(monkeypatch):
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(*args, **kwargs):
        raise socket.gaierror(socket.EAI_NONAME, "unknown host")

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
    result = await ngrok_probe.score_candidate("jp", "connect.jp.ngrok-agent.com:443")
    assert result["reachable"] is False
    assert result["failure_rate"] == 1.0
    assert result["p50_ms"] is None and result["effective_ms"] is None
    assert "DNS" in result["error"]


async def test_probe_candidates_sorts_by_reachability_and_effective_latency(monkeypatch):
    async def fake_score(key, url, **kwargs):
        rows = {
            "ap": {
                "key": "ap",
                "url": url,
                "reachable": True,
                "p50_ms": 80.0,
                "p90_ms": 90.0,
                "effective_ms": 80.0,
                "failure_rate": 0.0,
                "stall_rate": 0.0,
                "penalized_until": None,
                "error": "",
            },
            "jp": {
                "key": "jp",
                "url": url,
                "reachable": True,
                "p50_ms": 40.0,
                "p90_ms": 50.0,
                "effective_ms": 40.0,
                "failure_rate": 0.0,
                "stall_rate": 0.0,
                "penalized_until": None,
                "error": "",
            },
            "au": {
                "key": "au",
                "url": url,
                "reachable": False,
                "p50_ms": None,
                "p90_ms": None,
                "effective_ms": None,
                "failure_rate": 1.0,
                "stall_rate": 0.0,
                "penalized_until": None,
                "error": "All TLS probes failed.",
            },
        }
        return rows[key]

    monkeypatch.setattr(ngrok_probe, "score_candidate", fake_score)
    results = await ngrok_probe.probe_candidates(candidates=NGROK_ROUTE_CANDIDATES[:3])
    assert [row["key"] for row in results] == ["jp", "ap", "au"]
    assert [row["url"] for row in results] == [
        NGROK_ROUTE_URLS["jp"],
        NGROK_ROUTE_URLS["ap"],
        NGROK_ROUTE_URLS["au"],
    ]


async def test_probe_public_health_reports_success_and_failure(monkeypatch):
    created = []
    statuses: list[int] = []

    class Response:
        def __init__(self, status):
            self.status_code = status

    class FakeClient:
        def __init__(self, **kwargs):
            created.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url):
            assert url == "https://demo.example/manifest.webmanifest"
            await asyncio.sleep(0)
            return Response(statuses.pop())

    monkeypatch.setattr(ngrok_probe.httpx, "AsyncClient", FakeClient)
    statuses[:] = [200, 200, 200]
    healthy = await ngrok_probe.probe_public_health("demo.example", count=3, timeout=5.0)
    assert created == [{"trust_env": False, "timeout": 5.0, "follow_redirects": False}]
    assert healthy["ok"] is True
    assert healthy["probes"] == 3 and healthy["failures"] == 0
    assert healthy["p50_s"] >= 0 and healthy["p90_s"] >= 0
    assert healthy["checked_at"].endswith("+00:00")

    statuses[:] = [200, 200, 503]
    degraded = await ngrok_probe.probe_public_health("demo.example", count=3)
    assert degraded["ok"] is False
    assert degraded["probes"] == 3 and degraded["failures"] == 1
    assert degraded["checked_at"].endswith("+00:00")

    empty = await ngrok_probe.probe_public_health("", count=3)
    assert empty["ok"] is False and empty["failures"] == 3


@pytest.fixture
def remote_backend(tmp_path, monkeypatch):
    monkeypatch.setattr("syvrio.backend.infra.llm.catalog.model_metadata", lambda _: {})
    monkeypatch.setattr(
        "syvrio.backend.composition.service.warm_search_daemon", Mock(return_value=None)
    )
    entry, vault = _entry(tmp_path)
    config = Config(
        vault=vault,
        llm=LLMConfig(
            provider="custom", model="fake", api_key_env="SYVRIO_WEB_TEST_KEY", base_url=""
        ),
        chat=ChatConfig(
            auto_recall=0, recall_rewrite=False, extract_on_exit=False, max_tool_steps=4
        ),
        retrieval=RetrievalConfig(method="keyword"),
        search=SearchConfig(enabled=False, auto_start=False),
    )
    service = MemoryService(config, config_path=entry)
    service.initialize_files()
    owner = WebBackend(service=service)
    owner.startup()
    try:
        yield (
            owner,
            entry,
            TestClient(create_app(owner, autostart=False), base_url="http://127.0.0.1:8746"),
        )
    finally:
        owner.shutdown()


def test_remote_settings_http_get_put_and_probe(remote_backend, monkeypatch):
    owner, entry, client = remote_backend
    monkeypatch.setattr(
        "syvrio.backend.entries.http.routes.detect_ngrok_environment",
        lambda: {"ngrok_installed": True, "ngrok_token_configured": False},
    )
    initial = client.get("/api/settings/remote")
    assert initial.status_code == 200
    data = initial.json()
    assert RemoteSettingsResponse.model_validate(data)
    assert data["configured"] is False and data["domain"] == ""
    assert data["ngrok_installed"] is True and data["ngrok_token_configured"] is False
    assert data["share_active"] is False and data["runtime"] is None
    assert data["auto_route"] is False and data["preferred_route"] == ""
    assert data["candidates"] == [{"key": k, "url": u} for k, u in NGROK_ROUTE_CANDIDATES]
    assert data["scores"] == [] and data["scores_at"] is None

    # 未在本地完成分享配置前，PUT 必须返回 422。
    blocked = client.put("/api/settings/remote", json={"auto_route": True})
    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "invalid_request"

    # 本地配置完成后才允许更新线路开关与偏好。
    configure_web_share(owner.app_service.settings.config, entry, "demo.example", "123", save=True)

    invalid = client.put("/api/settings/remote", json={"preferred_route": "xx"})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "invalid_request"

    updated = client.put(
        "/api/settings/remote", json={"auto_route": True, "preferred_route": " JP "}
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["configured"] is True and body["domain"] == "demo.example"
    assert body["auto_route"] is True and body["preferred_route"] == "jp"
    assert load_config(entry).web_share == WebShareConfig("demo.example", "123", True, "jp")

    async def fake_probe():
        return [
            {
                "key": "jp",
                "url": NGROK_ROUTE_URLS["jp"],
                "reachable": True,
                "p50_ms": 40.0,
                "p90_ms": 50.0,
                "effective_ms": 40.0,
                "failure_rate": 0.0,
                "stall_rate": 0.0,
                "penalized_until": None,
                "error": "",
            },
            {
                "key": "ap",
                "url": NGROK_ROUTE_URLS["ap"],
                "reachable": True,
                "p50_ms": 80.0,
                "p90_ms": 90.0,
                "effective_ms": 80.0,
                "failure_rate": 0.0,
                "stall_rate": 0.0,
                "penalized_until": None,
                "error": "",
            },
        ]

    monkeypatch.setattr("syvrio.backend.entries.http.routes.probe_candidates", fake_probe)
    probed = client.post("/api/settings/remote/probe")
    assert probed.status_code == 200
    result = probed.json()
    assert [row["key"] for row in result["scores"]] == ["jp", "ap"]
    assert result["scores_at"] and result["scores_at"].endswith("+00:00")
    assert result["preferred_route"] == "jp" and result["auto_route"] is True

    # 测速结果缓存在常驻进程内存中，后续 GET 可直接复用。
    cached = client.get("/api/settings/remote").json()
    assert cached["scores"] == result["scores"]
    assert cached["scores_at"] == result["scores_at"]

    with_body = client.post("/api/settings/remote/probe", json={"switch": False})
    assert with_body.status_code == 200 and len(with_body.json()["scores"]) == 2
