"""联网搜索设置：路由校验、云端 Key 管理与额度视图。

Web 设置面板与 `syvrio setup` 共用这里的 Key 检查、本地服务就绪判断、抓取能力判断与
暂停恢复。保存只经注入的路由写入端口（默认保留注释地改写入口配置），Key 只经注入的
凭据端口读写；所有返回值只有 has_key 布尔量，绝不携带 Key 明文。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from pathlib import Path

from syvrio.backend.infra.config import (
    Config,
    ConfigError,
    SearchConfig,
    SearchRouting,
    default_config_path,
    default_routing,
    default_searxng_url,
    read_api_key,
    update_search_routing,
)
from syvrio.backend.infra.security.credentials import delete_api_key, save_api_key
from syvrio.backend.shared.paths import SyvrioPaths

from ..models import (
    ProviderSpec,
    ProviderUsageView,
    SearchProviderView,
    SearchSettingsError,
    SearchSettingsView,
    SettingsUpdate,
)
from ..repo.pauses import ProviderPause, ProviderPauses
from ..repo.usage import ProviderUsage, usage_month
from .daemon import daemon_ready
from .providers.catalog import (
    OPEN_WEBSEARCH,
    PROVIDERS,
    SEARXNG,
    supports_fetch,
    uses_websearch_daemon,
)
from .providers.searxng import instance_reachable
from .quota import QuotaSnapshots, quota_snapshots

MAX_KEY_LENGTH = 4096
KEY_AUTH = "key"
ANONYMOUS_AUTH = "anonymous"
LOCAL_AUTH = "local"
# 本地服务可用性探测结果的缓存时长（秒）：连续读取设置时不反复连接。
PROBE_TTL = 60.0


def shared_key_providers(credential_name: str) -> set[str]:
    """共用同一凭据条目的供应商（如知乎站内与全网）：增删 Key 要整组处理。"""
    if not credential_name:
        return set()
    return {name for name, spec in PROVIDERS.items() if spec.credential_name == credential_name}


def tidy_names(names: Sequence[str]) -> list[str]:
    """去掉空白项与重复项，保持先后顺序。"""
    return list(dict.fromkeys(name.strip() for name in names if name.strip()))


def fetch_block_reason(name: str, transport: str) -> str:
    """当前传输下不能抓取的原因；可抓取时返回空串。"""
    if supports_fetch(name, transport):
        return ""
    # open-websearch 只有 HTTP 传输能抓取；searxng 本身没有抓取能力。
    return "mcp_transport" if name == OPEN_WEBSEARCH else "unsupported"


def missing_setup(name: str, search: SearchConfig) -> str:
    """本地与自托管供应商还不能启用的原因；云端供应商与已就绪的返回空串。

    SearXNG 的实例地址改过就直接算已配置，不去连接；仍是内置默认值时，配置分不出
    「没配置」和「实例就在默认地址」（例如跑在容器里），只能看那个地址上有没有服务在应答。
    open-websearch 要 daemon 已在运行，或本机找得到启动它的命令。探测的都是本机地址。
    """
    if name == SEARXNG:
        if search.searxng_base_url != default_searxng_url():
            return ""
        # 探测函数在调用时才从本模块取值，测试可以整体替换。
        return "" if instance_reachable(search.searxng_base_url) else "instance_url"
    if name == OPEN_WEBSEARCH:
        return "" if daemon_ready(search) else "daemon"
    return ""


def key_check(name: str, has_key: Callable[[str], bool]) -> tuple[bool, str]:
    """启用某供应商前的 Key 检查，返回 (能否启用, 提示)。

    缺少必需 Key 时不能启用；可选 Key 缺失时可以启用，但提示将以匿名模式运行。
    """
    spec = PROVIDERS[name]
    if not spec.credential_name or has_key(spec.credential_name):
        return True, ""
    if not spec.optional_key:
        return False, f"{name} 未在凭据库中找到 API Key，无法启用。"
    return True, f"{name} 未配置 Key，将以匿名模式运行。"


def _name_lists(names: Sequence[str]) -> list[str]:
    if any(not isinstance(name, str) for name in names):
        raise SearchSettingsError("invalid_names")
    return tidy_names(names)


def validate_routing(
    search_providers: Sequence[str],
    fetch_providers: Sequence[str],
    *,
    transport: str,
    has_key: Callable[[str], bool],
    unconfigured: Callable[[str], str] | None = None,
) -> tuple[list[str], list[str]]:
    """保存前校验并规整路由，返回 (search, fetch)；不合法时抛出，调用方不得落盘。

    unconfigured 返回某供应商尚未就绪的原因；由调用方决定哪些供应商需要检查，
    例如已经在路由里的即使当前不可用也允许保留。
    """
    search = _name_lists(search_providers)
    fetch = _name_lists(fetch_providers)
    for name in (*search, *fetch):
        if name not in PROVIDERS:
            raise SearchSettingsError("unknown_provider", provider=name)
    if not search:
        raise SearchSettingsError("no_search_provider")
    for name in fetch:
        reason = fetch_block_reason(name, transport)
        if reason:
            raise SearchSettingsError(
                "fetch_unsupported" if reason == "unsupported" else "fetch_mcp_transport",
                provider=name,
            )
    # 同时出现在两组路由里的供应商只检查一次。
    for name in dict.fromkeys((*search, *fetch)):
        allowed, _hint = key_check(name, has_key)
        if not allowed:
            raise SearchSettingsError("key_required", provider=name)
        # 本地与自托管服务要先具备运行条件，才能被启用。
        if unconfigured is not None and (reason := unconfigured(name)):
            raise SearchSettingsError(reason, provider=name)
    return search, fetch


class SearchSettingsService:
    """联网搜索设置的用例层；端口全部可注入，测试不触碰真实凭据库与网络。"""

    def __init__(
        self,
        config: Config,
        paths: SyvrioPaths,
        *,
        config_path: Path | None = None,
        read_key: Callable[[str], str] = read_api_key,
        save_key: Callable[[str, str], bool] = save_api_key,
        delete_key: Callable[[str], bool] = delete_api_key,
        pauses: ProviderPauses | None = None,
        usage: ProviderUsage | None = None,
        quotas: QuotaSnapshots | None = None,
        save_routing: Callable[[Path | None, Config, SearchRouting | None], None] = (
            update_search_routing
        ),
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.path = config_path or default_config_path()
        self.read_key = read_key
        self.save_key = save_key
        self.delete_key = delete_key
        self.save_routing = save_routing
        self.clock = clock
        self.pauses = pauses if pauses is not None else ProviderPauses(paths, clock=clock)
        self.usage = usage if usage is not None else ProviderUsage(paths, clock=clock)
        self.quotas = quotas if quotas is not None else quota_snapshots()
        # 本地服务可用性的探测结果：{供应商: (探测时刻, 未就绪原因)}。
        self._probes: dict[str, tuple[float, str]] = {}

    # ---------- 查询 ----------

    def view(self) -> SearchSettingsView:
        """首屏视图：额度只读进程内缓存，从不访问上游。"""
        search = self.config.search
        counted = self.usage.month()
        month = usage_month(self.clock())
        paused = self.pauses.active()
        return SearchSettingsView(
            enabled=search.enabled,
            transport=search.transport,
            search_providers=tidy_names(search.providers),
            fetch_providers=tidy_names(self.config.fetch.providers),
            providers=[
                self._provider(name, spec, counted, month, paused.get(name))
                for name, spec in PROVIDERS.items()
            ],
        )

    def _provider(
        self,
        name: str,
        spec: ProviderSpec,
        counted: dict[tuple[str, str], int],
        month: str,
        pause: ProviderPause | None,
    ) -> SearchProviderView:
        transport = self.config.search.transport
        fetch = supports_fetch(name, transport)
        has_key = bool(spec.credential_name) and bool(self.read_key(spec.credential_name))
        missing = self._missing(name)
        return SearchProviderView(
            id=name,
            label=spec.title or spec.label,
            kind=spec.kind,
            search=True,
            fetch=fetch,
            fetch_reason="" if fetch else fetch_block_reason(name, transport),
            credential_name=spec.credential_name or "",
            key_required=bool(spec.credential_name) and not spec.optional_key,
            has_key=has_key,
            auth_mode=LOCAL_AUTH
            if not spec.credential_name
            else KEY_AUTH
            if has_key
            else ANONYMOUS_AUTH,
            paused=pause is not None,
            pause_reason=pause.reason if pause else "",
            resume_at=pause.resume_at if pause else None,
            quota_supported=self.quotas.supports(name),
            quota=self.quotas.current(name),
            usage=ProviderUsageView(
                month, counted.get((name, "search"), 0), counted.get((name, "fetch"), 0)
            ),
            configured=not missing,
            unconfigured=missing,
        )

    def _missing(self, name: str, *, fresh: bool = False) -> str:
        """本地服务尚未就绪的原因；云端供应商不做探测。

        读取设置时复用最近 PROBE_TTL 秒内的结果；保存前的校验总是重新探测，
        免得刚启动的实例要等缓存过期才能启用。探测结果都写回缓存，保存后的视图
        不会把刚启用的服务又报成未就绪。
        """
        if PROVIDERS[name].kind == "cloud":
            return ""
        cached = self._probes.get(name)
        now = self.clock()
        if fresh or cached is None or now - cached[0] > PROBE_TTL:
            cached = (now, missing_setup(name, self.config.search))
            self._probes[name] = cached
        return cached[1]

    # ---------- 路由 ----------

    def apply(
        self, enabled: bool, search_providers: Sequence[str], fetch_providers: Sequence[str]
    ) -> SettingsUpdate:
        if type(enabled) is not bool:
            raise SearchSettingsError("invalid_enabled")
        before = self._daemon_active()
        # 只拦新启用的本地服务：已经在路由里的即使当前不可用，也允许保留或关闭。
        routed = set(self.config.search.providers) | set(self.config.fetch.providers)
        search, fetch = validate_routing(
            search_providers,
            fetch_providers,
            transport=self.config.search.transport,
            has_key=self._has_key,
            unconfigured=lambda name: "" if name in routed else self._missing(name, fresh=True),
        )
        self._save(SearchRouting(enabled, search, fetch))
        return SettingsUpdate(self.view(), self._daemon_newly_active(before))

    def reset(self) -> SettingsUpdate:
        """移除本地路由覆盖，回到默认路由；注释与其他配置保持不变。"""
        before = self._daemon_active()
        self._save(None)
        return SettingsUpdate(self.view(), self._daemon_newly_active(before))

    def _has_key(self, env_name: str) -> bool:
        return bool(self.read_key(env_name))

    def _save(self, routing: SearchRouting | None) -> None:
        try:
            self.save_routing(self.path, self.config, routing)
        except (ConfigError, OSError) as exc:
            # 具体原因只留在异常链里；终端文案可能是中文，不透给接口客户端。
            raise SearchSettingsError("config_unwritable", detail=str(exc)) from exc

    def _daemon_active(self) -> bool:
        search = self.config.search
        return (
            search.enabled
            and uses_websearch_daemon(search.transport)
            and (
                OPEN_WEBSEARCH in search.providers or OPEN_WEBSEARCH in self.config.fetch.providers
            )
        )

    def _daemon_newly_active(self, before: bool) -> bool:
        """本次变更是否让本地 daemon 第一次进入路由；由装配方决定是否后台探活。"""
        return not before and self._daemon_active() and self.config.search.auto_start

    # ---------- Key 与暂停 ----------

    def set_key(self, provider_id: str, api_key: str) -> SearchSettingsView:
        spec = PROVIDERS.get(provider_id)
        if spec is None or not spec.credential_name:
            raise SearchSettingsError("key_not_supported", provider=provider_id)
        key = api_key.strip()
        if (
            not key
            or len(key) > MAX_KEY_LENGTH
            or any(ord(char) < 32 or ord(char) == 127 for char in key)
        ):
            raise SearchSettingsError(
                "invalid_key", provider=provider_id, detail=str(MAX_KEY_LENGTH)
            )
        if not self.save_key(spec.credential_name, key):
            raise SearchSettingsError("key_save_failed", provider=provider_id)
        # 共用同一凭据的供应商（如知乎站内与全网）一起清：换 Key 通常意味着
        # 额度或账号已恢复，清掉缓存的额度与因额度不足留下的暂停。
        for name in shared_key_providers(spec.credential_name):
            self.quotas.clear(name)
            if self.pauses.get(name):
                self.pauses.resume(name)
        return self.view()

    def remove_key(self, provider_id: str) -> SettingsUpdate:
        spec = PROVIDERS.get(provider_id)
        if spec is None or not spec.credential_name:
            raise SearchSettingsError("key_not_supported", provider=provider_id)
        if self.read_key(spec.credential_name) and not self.delete_key(spec.credential_name):
            raise SearchSettingsError("key_delete_failed", provider=provider_id)
        shared = shared_key_providers(spec.credential_name)
        for name in shared:
            self.quotas.clear(name)
            if self.pauses.get(name):
                self.pauses.resume(name)
        if spec.optional_key:
            # 可选 Key 的供应商回到匿名模式，路由保持不变。
            return SettingsUpdate(self.view(), False)
        search = [name for name in self.config.search.providers if name not in shared]
        fetch = [name for name in self.config.fetch.providers if name not in shared]
        if len(search) == len(self.config.search.providers) and len(fetch) == len(
            self.config.fetch.providers
        ):
            # 不在路由中的供应商：只删 Key，不改写配置。
            return SettingsUpdate(self.view(), False)
        before = self._daemon_active()
        defaults = default_routing()
        search = search or list(defaults.search_providers)
        try:
            search, fetch = validate_routing(
                search,
                fetch,
                transport=self.config.search.transport,
                has_key=self._has_key,
            )
        except SearchSettingsError:
            # 手工编辑的配置里可能残留其他缺 Key 的必需项；此时整组路由回到默认。
            search, fetch = list(defaults.search_providers), list(defaults.fetch_providers)
        self._save(SearchRouting(self.config.search.enabled, search, fetch))
        return SettingsUpdate(self.view(), self._daemon_newly_active(before))

    def resume(self, provider_id: str) -> SearchSettingsView:
        """手动恢复被暂停的供应商；与 `syvrio setup` 的恢复入口共用同一存储。"""
        if provider_id not in PROVIDERS:
            raise SearchSettingsError("unknown_provider", provider=provider_id)
        self.pauses.resume(provider_id)
        return self.view()

    def refresh_quota(self, provider_id: str) -> SearchProviderView:
        """显式刷新：只有登记了官方额度接口的供应商才访问上游，其余只回缓存。"""
        if provider_id not in PROVIDERS:
            raise SearchSettingsError("unknown_provider", provider=provider_id)
        self.quotas.refresh(provider_id)
        counted = self.usage.month()
        return self._provider(
            provider_id,
            PROVIDERS[provider_id],
            counted,
            usage_month(self.clock()),
            self.pauses.get(provider_id),
        )
