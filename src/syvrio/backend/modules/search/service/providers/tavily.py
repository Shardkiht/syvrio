"""Tavily Search API 适配器（Basic 深度，默认关闭一切附加计费项）。

auto_parameters=false：不让上游自动升级到 Advanced 消耗更多 Credit；
include_answer/raw_content/images 均关闭，只取网页结果。
"""

from __future__ import annotations

import time
from typing import Any, Callable

import httpx

from syvrio.backend.modules.search.models import (
    FetchQuery,
    FetchResult,
    ProviderError,
    ProviderErrorKind,
    QuotaSnapshot,
    SearchQuery,
    SearchResult,
)
from syvrio.backend.modules.search.service.base import truncate_fetch_content
from syvrio.backend.modules.search.service.providers.catalog import PROVIDERS

from ..http_client import JsonApiClient

NAME = "tavily"
DEFAULT_BASE_URL = "https://api.tavily.com"
# 官方用量接口：只读账户用量，不计费。
USAGE_PATH = "/usage"


class TavilySearchProvider:
    name = NAME
    capabilities = {"search"}

    def __init__(
        self,
        api_key: str,
        timeout: float = 10.0,
        base_url: str = DEFAULT_BASE_URL,
        depth: str = "basic",
        client_factory: Callable[[], httpx.Client] | None = None,
    ):
        self._client = JsonApiClient(NAME, base_url, timeout, client_factory)
        self._client.error_mapper = _api_error
        self._api_key = api_key
        self._depth = depth if depth in ("basic", "advanced") else "basic"

    def search(self, query: SearchQuery) -> list[SearchResult]:
        body = {
            "query": query.objective.strip() or query.query,
            "search_depth": self._depth,
            "max_results": max(1, min(query.limit, 20)),
            "include_answer": False,
            "include_raw_content": False,
            "include_images": False,
            "auto_parameters": False,
            "include_usage": True,
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        response = self._client.post_json(
            "/search",
            body,
            headers,
            timeout=self._client.effective_timeout(query.timeout),
        )
        payload = self._client.parse_json(response)
        results = payload.get("results")
        if results is None:
            return []
        if not isinstance(results, list):
            raise ProviderError(NAME, ProviderErrorKind.BAD_RESPONSE, "results 字段类型异常")
        mapped = [_map_result(item) for item in results]
        return [item for item in mapped if item is not None]


class TavilyFetchProvider:
    """Tavily Extract（Basic 档）：单 URL 抓取，不启用 Advanced 等计费能力。"""

    name = NAME
    capabilities = {"fetch"}

    def __init__(
        self,
        api_key: str,
        timeout: float = 10.0,
        base_url: str = DEFAULT_BASE_URL,
        client_factory: Callable[[], httpx.Client] | None = None,
    ):
        self._client = JsonApiClient(NAME, base_url, timeout, client_factory)
        self._client.error_mapper = _api_error
        self._api_key = api_key

    def fetch(self, query: FetchQuery) -> FetchResult:
        # 只传 urls：不带 query/extract_depth/chunks_per_source，保持 Basic 语义。
        body = {"urls": [query.url]}
        headers = {"Authorization": f"Bearer {self._api_key}"}
        response = self._client.post_json("/extract", body, headers)
        payload = self._client.parse_json(response)
        results = payload.get("results")
        if not isinstance(results, list) or not results:
            # HTTP 200 也可能全部失败：错误原因在 failed_results[].error。
            raise ProviderError(NAME, ProviderErrorKind.BAD_RESPONSE, _failed_reason(payload))
        item = results[0] if isinstance(results[0], dict) else {}
        content = str(item.get("raw_content") or "").strip()
        if not content:
            raise ProviderError(NAME, ProviderErrorKind.BAD_RESPONSE, "未返回正文")
        url = str(item.get("url") or "").strip() or query.url
        text, truncated = truncate_fetch_content(content, query.max_chars)
        # Extract 不返回标题；按惯例以最终 URL 充当。
        return FetchResult(
            url=query.url,
            final_url=url,
            title=url,
            content=text,
            truncated=truncated,
        )


class TavilyQuota:
    """官方用量接口 GET /usage：返回账户套餐的额度与已用量，不产生搜索计费。

    key.limit 为 null 表示这把 Key 不单独限量，额度以账户套餐为准。
    Key 在查询时才读取：面板里换了 Key 立即生效。
    """

    name = NAME

    def __init__(
        self,
        read_key: Callable[[str], str],
        *,
        timeout: float = 10.0,
        base_url: str = DEFAULT_BASE_URL,
        client_factory: Callable[[], httpx.Client] | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self._client = JsonApiClient(NAME, base_url, timeout, client_factory)
        self._client.error_mapper = _api_error
        self._read_key = read_key
        self._clock = clock

    def quota(self) -> QuotaSnapshot:
        key = self._read_key(PROVIDERS[NAME].credential_name)
        if not key:
            # 没有 Key 不发请求：上游只会回 401。
            raise ProviderError(NAME, ProviderErrorKind.AUTH, "未配置 API Key")
        response = self._client.get_json(USAGE_PATH, {"Authorization": f"Bearer {key}"})
        payload = self._client.parse_json(response)
        scoped = _object(payload.get("key"))
        account = _object(payload.get("account"))
        # Key 单独限量时以它为准，否则看账户套餐的额度与用量。
        own_limit = _number(scoped, "limit")
        limit = own_limit if own_limit is not None else _number(account, "plan_limit")
        used = _number(scoped, "usage") if own_limit is not None else _number(account, "plan_usage")
        remaining = limit - used if limit is not None and used is not None else None
        return QuotaSnapshot(
            provider=NAME,
            limit=limit,
            # 已用量可能超过额度（按量付费），剩余不记成负数。
            remaining=max(remaining, 0) if remaining is not None else None,
            reset_at=None,
            window="",
            source="upstream",
            at=self._clock(),
        )


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _number(source: dict[str, Any], name: str) -> int | None:
    value = source.get(name)
    # JSON 里的数字可能是 int 或 float；bool 是 int 的子类，不能当额度。
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    return None


def _failed_reason(payload: dict[str, Any]) -> str:
    failed = payload.get("failed_results")
    if isinstance(failed, list) and failed and isinstance(failed[0], dict):
        reason = str(failed[0].get("error") or "").strip()
        if reason:
            return f"抓取失败：{reason}"
    return "抓取结果为空"


def _map_result(item: Any) -> SearchResult | None:
    if not isinstance(item, dict):
        return None
    url = str(item.get("url") or "").strip()
    if not url:
        return None
    published = item.get("published_date")
    return SearchResult(
        title=str(item.get("title") or "").strip() or url,
        url=url,
        snippet=str(item.get("content") or "").strip(),
        published=str(published).strip() if published else None,
        provider=NAME,
    )


def _api_error(status: int, payload: dict) -> ProviderError | None:
    if status in (432, 433):
        reason = "plan_usage_limit" if status == 432 else "pay_as_you_go_limit"
        return ProviderError(
            NAME, ProviderErrorKind.QUOTA, reason, code=str(status), pause_reason=reason
        )
    return None
