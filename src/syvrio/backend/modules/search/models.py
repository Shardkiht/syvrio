"""网页搜索与抓取相关的领域数据类：查询、结果、失败、尝试、缓存与供应商规格。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Literal

from pydantic import ConfigDict, with_config

from syvrio.backend.infra.base.errors import SyvrioError

__all__ = [
    "CachedSearch",
    "ProviderErrorKind",
    "ProviderError",
    "ProviderUsageView",
    "QuotaSnapshot",
    "SearchFailure",
    "SearchOutcome",
    "SearchAttempt",
    "FetchQuery",
    "FetchResult",
    "ProviderPause",
    "ProviderSpec",
    "SearchProviderView",
    "SearchQuery",
    "SearchResult",
    "SearchSettingsError",
    "SearchSettingsView",
    "SettingsUpdate",
]

if TYPE_CHECKING:
    from syvrio.backend.modules.search.protocols import SearchProvider


@with_config(ConfigDict(extra="forbid"))
@dataclass(slots=True)
class SearchQuery:
    query: str
    limit: int = 5
    lang: str | None = None
    freshness: str | None = None
    # 指定上游搜索引擎（bing/baidu/sogou...）；空表示用 provider 的默认配置。
    engines: tuple[str, ...] = ()
    # 会话上下文里的补充关键词（人物全名、项目、产品），用于短名称消歧；
    # 只参与派生查询变体和相关性判断，不改变原始 query 的语义。
    context_terms: tuple[str, ...] = ()
    # 可选的完整自然语言问题或检索目标；自然语言型供应商优先使用它，
    # 关键词型供应商仍只使用 query。
    objective: str = ""
    # 单次请求超时上限（秒）；由 router 按剩余预算下发，None 表示用 provider 默认。
    timeout: float | None = None
    # LLM 推荐的有序 Provider 列表；空表示使用配置顺序。
    providers: tuple[str, ...] = ()
    # auto：逐家尝试并允许回退；compare：尽量完成至少两家交叉验证；
    # strict：只调用 providers 指定的来源，不自动扩展。
    strategy: str = "auto"


@dataclass(slots=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    published: str | None = None
    provider: str = ""
    # 结果实际来自哪个上游搜索引擎（bing/baidu/...）；provider 字段始终是 Syvrio 的
    # SearchProvider 名，二者不能混用。
    engine: str = ""


@dataclass(slots=True)
class FetchQuery:
    url: str
    max_chars: int | None = None


@dataclass(slots=True)
class FetchResult:
    url: str
    final_url: str
    title: str
    content: str
    truncated: bool = False
    site_name: str = ""
    content_kind: Literal["page", "excerpts"] = "page"
    provider: str = ""
    quota_exhausted: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ProviderPause:
    reason: str
    resume_at: float | None


@dataclass(frozen=True)
class ProviderSpec:
    # 终端里展示的中文说明。
    label: str
    credential_name: str | None = None
    optional_key: bool = False
    fetch: bool = True
    # local：本地 daemon；self_hosted：自托管服务；cloud：使用 Key 的云端服务。
    kind: str = "cloud"
    # 供接口客户端展示的名称；留空时沿用 label。
    title: str = ""
    # 输入风格：keyword 只用 query；natural 优先使用 objective；dual 同时发送 objective 与 query。
    query_style: Literal["keyword", "natural", "dual"] = "keyword"


@dataclass(frozen=True)
class SearchAttempt:
    name: str
    provider: SearchProvider
    query: SearchQuery
    engine_slot: int


class ProviderErrorKind(str, Enum):
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    NETWORK = "network"
    BAD_RESPONSE = "bad_response"
    UNAVAILABLE = "unavailable"
    # 鉴权失效/权限不足（401/403）与配额/余额限制（402、额度用尽）；
    # 不做快速重试，也不得把这类失败缓存成空结果。
    AUTH = "auth"
    QUOTA = "quota"


class ProviderError(SyvrioError, Exception):
    def __init__(
        self,
        provider: str,
        kind: ProviderErrorKind | str,
        detail: str = "",
        *,
        code: str = "",
        pause_reason: str = "",
        resume_at: float | None = None,
        quota_exhausted: list[str] | None = None,
    ):
        self.code = code
        self.pause_reason = pause_reason
        self.resume_at = resume_at
        self.quota_exhausted = quota_exhausted or []
        self.provider = provider
        self.kind = kind if isinstance(kind, ProviderErrorKind) else ProviderErrorKind(kind)
        self.detail = detail
        super().__init__(f"{provider}: {self.kind.value}: {detail}".rstrip(": "))

    def to_dict(self) -> dict[str, str]:
        return {"provider": self.provider, "kind": self.kind.value, "detail": self.detail}


@dataclass(slots=True)
class SearchFailure:
    provider: str
    kind: str
    detail: str = ""

    @classmethod
    def from_error(cls, error: ProviderError) -> "SearchFailure":
        return cls(provider=error.provider, kind=error.kind.value, detail=error.detail)

    def to_dict(self) -> dict[str, str]:
        return {"provider": self.provider, "kind": self.kind, "detail": self.detail}


def exhausted_providers(failures: Sequence[SearchFailure]) -> list[str]:
    return list(dict.fromkeys(item.provider for item in failures if item.kind == "quota"))


@dataclass(slots=True)
class SearchOutcome:
    results: list[SearchResult] = field(default_factory=list)
    provider: str = ""
    failed: list[SearchFailure] = field(default_factory=list)
    hint: str = ""
    cached: bool = False
    # 实际尝试过的 Provider 顺序与策略，便于 TUI/调试区分回退与交叉验证。
    attempted: list[str] = field(default_factory=list)
    strategy: str = "auto"
    # compare 的验证状态：complete / incomplete；其他策略为空。
    verification: str = ""

    def to_payload(self) -> dict:
        payload: dict = {
            "results": [
                {
                    "title": result.title,
                    "url": result.url,
                    "snippet": result.snippet,
                    "published": result.published,
                    "provider": result.provider,
                    "engine": result.engine,
                }
                for result in self.results
            ],
            "provider": self.provider,
            "attempted": list(self.attempted),
            "strategy": self.strategy,
            "verification": self.verification,
            "failed": [failure.to_dict() for failure in self.failed],
            "quota_exhausted": exhausted_providers(self.failed),
        }
        if self.hint:
            payload["hint"] = self.hint
        return payload


@dataclass(slots=True)
class CachedSearch:
    results: list[SearchResult]
    provider: str
    strategy: str = "auto"
    attempted: list[str] = field(default_factory=list)
    contributors: list[str] = field(default_factory=list)
    # complete / incomplete / ""（非 compare 策略）。
    verification: str = ""
    failed: list[SearchFailure] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class QuotaSnapshot:
    """某一时刻的额度快照；数值都来自上游，未知为 None。"""

    provider: str
    limit: int | None
    remaining: int | None
    reset_at: float | None
    # 额度窗口的描述，例如 60s；未知为空串。
    window: str
    # upstream：官方额度接口；headers：正常请求响应头的被动采集。
    source: str
    at: float
    # 数值单位：空串表示计数（次）；usd_cents 表示美分金额（前端按美元格式化）。
    unit: str = ""


class SearchSettingsError(SyvrioError, Exception):
    """联网搜索设置被拒绝；reason 是入口层映射状态码与文案的稳定标识。

    文案不在这里拼接：入口层按 reason 从 ErrorMessage 取模板，provider 与 detail
    只作为模板参数和排查线索。
    """

    def __init__(self, reason: str, *, provider: str = "", detail: str = "") -> None:
        super().__init__(f"{reason}: {provider}" if provider else reason)
        self.reason = reason
        self.provider = provider
        self.detail = detail


@dataclass(frozen=True, slots=True)
class ProviderUsageView:
    """本机当月的真实上游请求数；缓存命中不计。"""

    month: str
    search: int
    fetch: int


@dataclass(frozen=True, slots=True)
class SearchProviderView:
    id: str
    label: str
    # local：本地 daemon；self_hosted：自托管；cloud：需要或可选 Key 的云端服务。
    kind: str
    search: bool
    fetch: bool
    # 当前不能抓取的原因标识（unsupported / mcp_transport）；可抓取时为空串。
    fetch_reason: str
    credential_name: str
    key_required: bool
    has_key: bool
    # key / anonymous / local；任何视图都不携带 Key 本身。
    auth_mode: str
    paused: bool
    pause_reason: str
    resume_at: float | None
    quota_supported: bool
    quota: QuotaSnapshot | None
    usage: ProviderUsageView
    # 本地与自托管供应商是否已具备运行条件；云端供应商恒为 true。
    configured: bool
    # 未就绪的原因：instance_url（默认地址上没有 SearXNG 实例）、daemon（本机无法运行
    # open-websearch）；已就绪时为空串。
    unconfigured: str


@dataclass(frozen=True, slots=True)
class SearchSettingsView:
    enabled: bool
    transport: str
    search_providers: list[str]
    fetch_providers: list[str]
    providers: list[SearchProviderView]


@dataclass(frozen=True, slots=True)
class SettingsUpdate:
    """一次写入后的最新视图，以及是否需要在后台探活或启动本地 daemon。"""

    view: SearchSettingsView
    warm_daemon: bool
