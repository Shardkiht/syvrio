"""联网搜索设置用例的公共夹具：可设定的本机服务探测、注入端口与内存凭据库。"""

from __future__ import annotations

from pathlib import Path

from syvrio.backend.infra.config import (
    Config,
    FetchConfig,
    SearchConfig,
    SearchRouting,
    update_search_routing,
)
from syvrio.backend.modules.search.models import QuotaSnapshot
from syvrio.backend.modules.search.repo.pauses import ProviderPauses
from syvrio.backend.modules.search.repo.usage import ProviderUsage, usage_month
from syvrio.backend.modules.search.service import settings as settings_module
from syvrio.backend.modules.search.service.quota import QuotaSnapshots
from syvrio.backend.modules.search.service.settings import SearchSettingsService

NOW = 1_800_000_000.0
# 云端供应商及其凭据条目：只有这些供应商纳入 Key 管理。
CLOUD = {
    "anysearch": "ANYSEARCH_API_KEY",
    "parallel_mcp": "PARALLEL_API_KEY",
    "tavily": "TAVILY_API_KEY",
    "exa": "EXA_API_KEY",
    "you": "YDC_API_KEY",
}
ALL_KEYS = {env: f"synthetic-{name}" for name, env in CLOUD.items()}


def has_all_keys(env_name: str) -> bool:
    return env_name in ALL_KEYS


def local_search(**overrides: object) -> SearchConfig:
    """已启用、但不自动启动本地 daemon 的搜索配置；缺省只路由 open-websearch。"""
    values: dict = {"enabled": True, "auto_start": False, "providers": ["open_websearch"]}
    return SearchConfig(**{**values, **overrides})


class Probes:
    """替换后的本机服务探测：可以设定结果，并记录调用。"""

    def __init__(self, monkeypatch) -> None:
        self.instance = False
        self.daemon = False
        self.calls: list[str] = []
        # 默认当作本机既没有 SearXNG 实例，也没有 open-websearch daemon。
        monkeypatch.setattr(settings_module, "instance_reachable", self.reachable)
        monkeypatch.setattr(settings_module, "daemon_ready", self.ready)

    def reachable(self, _url: str) -> bool:
        self.calls.append("instance")
        return self.instance

    def ready(self, _search: SearchConfig) -> bool:
        self.calls.append("daemon")
        return self.daemon


class Rig:
    """一台设置服务：内存凭据库、记录式的路由写入和可控时钟。"""

    def __init__(
        self,
        tmp_path: Path,
        keys: dict[str, str] | None = None,
        *,
        search: SearchConfig | None = None,
        fetch: tuple[str, ...] = ("open_websearch",),
    ) -> None:
        self.config = Config(
            vault=tmp_path / "vault",
            search=search or local_search(),
            fetch=FetchConfig(providers=list(fetch)),
        )
        self.path = tmp_path / "service.toml"
        self.keys = dict(keys or {})
        self.saved: list[SearchRouting | None] = []
        self.fail_save = False
        self.fail_delete = False
        self.now = NOW
        paths = self.config.paths(self.path)
        self.pauses = ProviderPauses(paths, clock=lambda: self.now)
        self.usage = ProviderUsage(paths, clock=lambda: self.now)
        self.quotas = QuotaSnapshots(clock=lambda: self.now)
        self.service = SearchSettingsService(
            self.config,
            paths,
            config_path=self.path,
            read_key=lambda name: self.keys.get(name, ""),
            save_key=self._save_key,
            delete_key=self._delete_key,
            pauses=self.pauses,
            usage=self.usage,
            quotas=self.quotas,
            save_routing=self._save_routing,
            clock=lambda: self.now,
        )

    @property
    def month(self) -> str:
        return usage_month(self.now)

    def by_id(self, view=None) -> dict:
        return {item.id: item for item in (view or self.service.view()).providers}

    def _save_key(self, name: str, value: str) -> bool:
        if self.fail_save:
            return False
        self.keys[name] = value
        return True

    def _delete_key(self, name: str) -> bool:
        if self.fail_delete:
            return False
        self.keys.pop(name, None)
        return True

    def _save_routing(self, _path, config: Config, routing: SearchRouting | None) -> None:
        self.saved.append(routing)
        # 与真实端口一致：写入后原位发布，后续视图与校验读到的是保存后的路由。
        update_search_routing(None, config, routing)


class Source:
    """登记用的官方额度查询器：返回固定快照或抛出给定异常，并记录调用次数。"""

    def __init__(
        self, name: str, snapshot: QuotaSnapshot | None = None, error: Exception | None = None
    ) -> None:
        self.name = name
        self.snapshot = snapshot
        self.error = error
        self.calls = 0

    def quota(self) -> QuotaSnapshot:
        self.calls += 1
        if self.error is not None:
            raise self.error
        assert self.snapshot is not None
        return self.snapshot


def guard_network(monkeypatch) -> None:
    """禁止真实出网：只放行走 MockTransport 或本机回环地址的 HTTP 请求。"""
    import httpx

    original = httpx.Client.request

    def guarded(self, method, url, *args, **kwargs):
        host = httpx.URL(url).host
        local = host in {"127.0.0.1", "localhost", "::1"}
        if not local and not isinstance(self._transport, httpx.MockTransport):
            raise AssertionError(f"unexpected network request to {host}")
        return original(self, method, url, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "request", guarded)
