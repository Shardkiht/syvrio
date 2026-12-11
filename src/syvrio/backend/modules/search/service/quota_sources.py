"""官方额度查询器的登记入口。

只收录已实测核实的官方接口；没有的供应商不登记，额度只靠响应头被动采集与本机实耗。
"""

from __future__ import annotations

from collections.abc import Callable

from syvrio.backend.infra.config import read_api_key
from syvrio.backend.modules.search.protocols import QuotaQueryable

from .providers.tavily import TavilyQuota
from .providers.you import YouQuota
from .providers.zhihu import ZhihuQuota


def official_quota_sources(read_key: Callable[[str], str] = read_api_key) -> list[QuotaQueryable]:
    # 知乎两个搜索池共享同一 Access Secret，聚合成一条额度，只登记一个查询源。
    return [TavilyQuota(read_key), YouQuota(read_key), ZhihuQuota(read_key)]
