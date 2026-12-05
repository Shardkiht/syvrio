"""网页搜索与抓取契约：供应商需提供的能力。"""

from __future__ import annotations

from typing import Protocol

from syvrio.backend.modules.search.models import (
    FetchQuery,
    FetchResult,
    QuotaSnapshot,
    SearchQuery,
    SearchResult,
)

__all__ = [
    "FetchProvider",
    "QuotaQueryable",
    "SearchProvider",
]


class SearchProvider(Protocol):
    name: str
    capabilities: set[str]

    def search(self, query: SearchQuery) -> list[SearchResult]: ...


class FetchProvider(Protocol):
    name: str
    capabilities: set[str]

    def fetch(self, query: FetchQuery) -> FetchResult: ...


class QuotaQueryable(Protocol):
    """可主动查询账户额度的供应商；只在存在公开的官方额度接口时实现。"""

    name: str

    def quota(self) -> QuotaSnapshot: ...
