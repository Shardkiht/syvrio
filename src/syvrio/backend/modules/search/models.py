"""网页搜索与抓取相关的领域数据类：查询、结果、失败、尝试、缓存与供应商规格。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Literal

from pydantic import ConfigDict, with_config

from syvrio.backend.shared.errors import SyvrioError

__all__ = [
    "CachedSearch",
    "ProviderErrorKind",
    "ProviderError",
    "SearchFailure",
    "SearchOutcome",
    "SearchAttempt",
    "FetchQuery",
    "FetchResult",
    "ProviderPause",
    "ProviderSpec",
    "SearchQuery",
    "SearchResult",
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
    label: str
    key_env: str | None = None
    optional_key: bool = False
    fetch: bool = True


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
    # 本地单次搜索的请求次数预算耗尽：与厂商账户配额（quota）是两回事。
    BUDGET_EXHAUSTED = "budget_exhausted"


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
