"""云端供应商的额度快照：官方接口的短缓存（L1）与响应头的被动采集（L2）。

L1 只为存在公开官方额度接口的供应商登记查询器；本模块不假设任何厂商接口，
未登记时刷新返回「不支持」。L2 只在 JsonApiClient 既有的请求上读取标准限流头，
不额外发起请求。首屏读取只走缓存，从不访问上游。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping

from syvrio.backend.modules.search.models import QuotaSnapshot, SearchSettingsError
from syvrio.backend.modules.search.protocols import QuotaQueryable

CACHE_TTL = 60.0


def _header(headers: Mapping[str, object], name: str) -> str:
    """头名大小写不敏感；同时兼容 httpx.Headers 与普通字典。"""
    for key, value in headers.items():
        if str(key).lower() == name and value:
            return str(value).strip()
    return ""


def _integer(text: str) -> int | None:
    try:
        value = int(float(text))
    except ValueError:
        return None
    return value if value >= 0 else None


def parse_rate_headers(
    provider: str, headers: Mapping[str, object], *, now: float
) -> QuotaSnapshot | None:
    """解析 IETF RateLimit-* 与常见的 x-ratelimit-* 限流头；没有可识别的字段返回 None。"""
    limit = _header(headers, "ratelimit-limit")
    remaining = _header(headers, "ratelimit-remaining")
    reset = _header(headers, "ratelimit-reset")
    window = ""
    if limit:
        # 形如 100;w=60：限额与窗口秒数。
        amount, _, parameters = limit.partition(";")
        limit_value = _integer(amount)
        for parameter in parameters.split(";"):
            name, _, value = parameter.partition("=")
            seconds = _integer(value) if name.strip() == "w" else None
            if seconds:
                window = f"{seconds}s"
    else:
        limit_value = _integer(_header(headers, "x-ratelimit-limit"))
        remaining = remaining or _header(headers, "x-ratelimit-remaining")
        reset = reset or _header(headers, "x-ratelimit-reset")
    left = _integer(remaining) if remaining else None
    if limit_value is None and left is None:
        return None
    reset_at = None
    seconds = _integer(reset) if reset else None
    if seconds:
        # x-ratelimit-reset 多为绝对时间戳；其余按「还有多少秒」理解。
        reset_at = float(seconds) if seconds > 1_000_000_000 else now + seconds
    return QuotaSnapshot(provider, limit_value, left, reset_at, window, "headers", now)


class QuotaSnapshots:
    """进程内额度快照。读取只走缓存；只有显式刷新才访问已登记的官方接口。"""

    def __init__(self, *, ttl: float = CACHE_TTL, clock: Callable[[], float] = time.time):
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._upstream: dict[str, QuotaSnapshot] = {}
        self._headers: dict[str, QuotaSnapshot] = {}
        self._sources: dict[str, QuotaQueryable] = {}

    def register(self, source: QuotaQueryable) -> None:
        """登记官方额度查询器；没有可核实官方接口的供应商不应登记。"""
        with self._lock:
            self._sources[source.name] = source

    def supports(self, provider: str) -> bool:
        with self._lock:
            return provider in self._sources

    def clear(self, provider: str) -> None:
        """清除某供应商的全部缓存快照；换 Key 或删 Key 后调用，避免展示旧账号额度。"""
        with self._lock:
            self._upstream.pop(provider, None)
            self._headers.pop(provider, None)

    def note_headers(self, provider: str, headers: Mapping[str, object]) -> None:
        """被动采集：HTTP 客户端收到响应后调用，自身绝不抛出异常。"""
        try:
            snapshot = parse_rate_headers(provider, headers, now=self._clock())
            if snapshot is not None:
                with self._lock:
                    self._headers[provider] = snapshot
        except Exception:
            pass

    def current(self, provider: str) -> QuotaSnapshot | None:
        """缓存里的快照；从不访问上游。

        优先返回未过期的官方额度，其次有效的限流头快照；都已过期时仍回退到最近的
        官方额度旧快照，让首屏尽量显示上次结果而非空白（是否陈旧由 updated 时间戳体现）。
        限流头按窗口失效，过期后不再回退。真正刷新走 refresh()。
        """
        with self._lock:
            upstream = self._upstream.get(provider)
            headers = self._headers.get(provider)
        now = self._clock()
        if upstream is not None and now - upstream.at <= self._ttl:
            return upstream
        # 响应头快照每次真实请求都会覆盖，保留到下一次请求；已知重置时间的，过了就作废。
        if headers is not None and (headers.reset_at is None or now < headers.reset_at):
            return headers
        # 官方额度虽已过 TTL，仍作为首屏缓存回退，避免展示层明明有历史数据却显示为空。
        return upstream

    def refresh(self, provider: str) -> tuple[bool, QuotaSnapshot | None]:
        """显式刷新。返回 (是否支持官方查询, 快照)；不支持时只回缓存，不发请求。"""
        with self._lock:
            source = self._sources.get(provider)
        if source is None:
            return False, self.current(provider)
        try:
            snapshot = source.quota()
        except Exception as exc:
            raise SearchSettingsError("quota_unavailable", provider=provider) from exc
        with self._lock:
            self._upstream[provider] = snapshot
        return True, snapshot


_default = QuotaSnapshots()


def quota_snapshots() -> QuotaSnapshots:
    return _default


def note_response_headers(provider: str, headers: Mapping[str, object]) -> None:
    _default.note_headers(provider, headers)


def official_quota_sources(read_key=None):
    """官方额度查询器的登记入口：只收录已实测核实的官方接口。"""
    from syvrio.backend.infra.config import read_api_key

    from .providers.tavily import TavilyQuota
    from .providers.you import YouQuota
    from .providers.zhihu import ZhihuQuota

    reader = read_key or read_api_key
    return [TavilyQuota(reader), YouQuota(reader), ZhihuQuota(reader)]
