"""知乎开放平台适配器：站内搜索、全网搜索与官方额度查询。

两种搜索共用一个 Access Secret，但作为独立 provider 暴露，便于按信源选择。
知乎没有通用的任意正文抓取接口，因此不声明 fetch 能力。
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any, Callable
from urllib.parse import urlencode

import httpx

from syvrio.backend.modules.search.models import (
    ProviderError,
    ProviderErrorKind,
    QuotaSnapshot,
    SearchQuery,
    SearchResult,
)

from ..http_client import JsonApiClient

NAME = "zhihu"
GLOBAL_NAME = "zhihu_global"
DEFAULT_BASE_URL = "https://developer.zhihu.com"
KEY_ENV = "ZHIHU_ACCESS_SECRET"


class _ZhihuProvider:
    name = ""
    api_id = ""
    path = ""
    max_count = 10
    capabilities = {"search"}

    def __init__(
        self,
        api_key: str,
        timeout: float = 10.0,
        base_url: str = DEFAULT_BASE_URL,
        client_factory: Callable[[], httpx.Client] | None = None,
    ):
        self._client = JsonApiClient(self.name, base_url, timeout, client_factory)
        self._api_key = api_key

    def search(self, query: SearchQuery) -> list[SearchResult]:
        if not query.query.strip():
            raise ProviderError(self.name, ProviderErrorKind.BAD_RESPONSE, "查询关键词为空")
        params = urlencode(
            {"Query": query.query, "Count": max(1, min(query.limit, self.max_count))}
        )
        response = self._client.get_json(
            f"{self.path}?{params}",
            self._headers(),
            timeout=self._client.effective_timeout(query.timeout),
        )
        payload = self._client.parse_json(response)
        _check_code(self.name, payload)
        data = payload.get("Data")
        if not isinstance(data, dict):
            raise ProviderError(self.name, ProviderErrorKind.BAD_RESPONSE, "Data 字段类型异常")
        items = data.get("Items")
        if not isinstance(items, list):
            raise ProviderError(self.name, ProviderErrorKind.BAD_RESPONSE, "Items 字段类型异常")
        return [result for item in items if (result := _map_result(self.name, item)) is not None]

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "X-Request-Timestamp": str(int(time.time())),
            "Content-Type": "application/json",
        }


class ZhihuSearchProvider(_ZhihuProvider):
    name = NAME
    api_id = NAME
    path = "/api/v1/content/zhihu_search"
    max_count = 10


class ZhihuGlobalSearchProvider(_ZhihuProvider):
    name = GLOBAL_NAME
    api_id = "global_search"
    path = "/api/v1/content/global_search"
    max_count = 20


class _ZhihuQuota:
    """两个 APIID 共用同一个额度池，只报一份额度；routing 仍保持两个 provider。"""

    name = NAME
    api_ids = ("zhihu_search", "global_search")

    def __init__(
        self,
        read_key: Callable[[str], str],
        *,
        timeout: float = 10.0,
        base_url: str = DEFAULT_BASE_URL,
        client_factory: Callable[[], httpx.Client] | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self._client = JsonApiClient(self.name, base_url, timeout, client_factory)
        self._read_key = read_key
        self._clock = clock

    def quota(self) -> QuotaSnapshot:
        key = self._read_key(KEY_ENV)
        if not key:
            raise ProviderError(self.name, ProviderErrorKind.AUTH, "未配置 API Key")
        response = self._client.get_json(
            f"/api/v1/quota?APIIDs={','.join(self.api_ids)}",
            {
                "Authorization": f"Bearer {key}",
                "X-Request-Timestamp": str(int(self._clock())),
                "Content-Type": "application/json",
            },
        )
        payload = self._client.parse_json(response)
        _check_code(self.name, payload)
        data = payload.get("Data")
        if not isinstance(data, list):
            raise ProviderError(self.name, ProviderErrorKind.BAD_RESPONSE, "Data 字段类型异常")
        rows = {
            row.get("APIID"): row
            for row in data
            if isinstance(row, dict) and row.get("APIID") in self.api_ids
        }
        if set(rows) != set(self.api_ids):
            raise ProviderError(self.name, ProviderErrorKind.BAD_RESPONSE, "额度响应缺少目标 API")
        # 两个 APIID 共用同一个额度池，各自返回相同的 TotalQuota/RemainingQuota；
        # 取其中之一即可，绝不能相加（相加会让额度凭空翻倍）。
        shared = rows[self.api_ids[0]]
        limit = _number(shared, "TotalQuota")
        remaining = _number(shared, "RemainingQuota")
        return QuotaSnapshot(
            provider=self.name,
            limit=limit,
            remaining=remaining,
            reset_at=None,
            window="daily",
            source="upstream",
            at=self._clock(),
        )


class ZhihuQuota(_ZhihuQuota):
    name = NAME


def _check_code(provider: str, payload: dict[str, Any]) -> None:
    code = payload.get("Code")
    if code in (0, None):
        return
    if code == 20001:
        kind = ProviderErrorKind.AUTH
    elif code == 30002:
        kind = ProviderErrorKind.QUOTA
    elif code == 30001:
        kind = ProviderErrorKind.RATE_LIMIT
    else:
        kind = ProviderErrorKind.BAD_RESPONSE
    raise ProviderError(
        provider,
        kind,
        f"code={code}",
        code=str(code),
        pause_reason="quota_exhausted" if code == 30002 else "",
    )


def _map_result(provider: str, item: Any) -> SearchResult | None:
    if not isinstance(item, dict):
        return None
    url = str(item.get("Url") or "").strip()
    if not url:
        return None
    published = _published(item.get("EditTime"))
    return SearchResult(
        title=str(item.get("Title") or "").strip() or url,
        url=url,
        snippet=_text(item.get("ContentText")),
        published=published,
        provider=provider,
    )


def _text(value: Any) -> str:
    # 高亮只影响展示；搜索摘要统一返回纯文本。
    return str(value or "").replace("<em>", "").replace("</em>", "").strip()


def _published(value: Any) -> str | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, UTC).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _number(source: dict[str, Any], name: str) -> int | None:
    value = source.get(name)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    return None
