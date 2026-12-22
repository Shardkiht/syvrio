"""搜索与抓取共用的供应商目录、凭据要求和传输能力。"""

from __future__ import annotations

from collections.abc import Sequence

from syvrio.backend.modules.search.models import ProviderSpec

OPEN_WEBSEARCH = "open_websearch"
SEARXNG = "searxng"


PROVIDERS = {
    OPEN_WEBSEARCH: ProviderSpec(
        "open-websearch（免费，无需 Key）",
        title="open-websearch",
        kind="local",
        query_style="keyword",
    ),
    "anysearch": ProviderSpec(
        "AnySearch（匿名可用，可选 Key）",
        "ANYSEARCH_API_KEY",
        optional_key=True,
        title="AnySearch",
        query_style="keyword",
    ),
    "parallel_mcp": ProviderSpec(
        "Parallel MCP（匿名可用，可选 Key）",
        "PARALLEL_API_KEY",
        optional_key=True,
        title="Parallel MCP",
        query_style="dual",
    ),
    "searxng": ProviderSpec(
        "自托管 SearXNG（无需 Key）",
        fetch=False,
        kind="self_hosted",
        title="SearXNG",
        query_style="keyword",
    ),
    "tavily": ProviderSpec("Tavily", "TAVILY_API_KEY", title="Tavily", query_style="natural"),
    "exa": ProviderSpec("Exa", "EXA_API_KEY", title="Exa", query_style="natural"),
    "you": ProviderSpec("You.com", "YDC_API_KEY", title="You.com", query_style="natural"),
    "zhihu": ProviderSpec(
        "知乎站内搜索",
        "ZHIHU_ACCESS_SECRET",
        fetch=False,
        title="Zhihu",
        query_style="keyword",
    ),
    "zhihu_global": ProviderSpec(
        "知乎全网搜索",
        "ZHIHU_ACCESS_SECRET",
        fetch=False,
        title="Zhihu Global",
        query_style="keyword",
    ),
}
# 云端供应商：有凭据条目，才纳入 Key 管理、额度展示与实耗统计。
CLOUD_PROVIDERS = frozenset(name for name, spec in PROVIDERS.items() if spec.credential_name)


def provider_selection_guidance(providers: Sequence[str]) -> str:
    """按实际启用的供应商生成场景说明；不参与路由或结果排序。"""
    enabled = set(providers)
    scenarios = (
        ("anysearch", "中文补查用 anysearch"),
        ("exa", "英文技术资料优先 exa"),
        ("tavily", "英文补查用 tavily"),
        ("parallel_mcp", "复杂资料用 parallel_mcp"),
        ("zhihu", "知乎站内问答用 zhihu"),
        ("zhihu_global", "知乎全网搜索用 zhihu_global"),
    )
    hints = "；".join(hint for name, hint in scenarios if name in enabled)
    return f"按目标信源选择：{hints}。" if hints else ""


def uses_websearch_daemon(transport: str) -> bool:
    # 只有 MCP 使用 stdio；其余沿用适配器的 HTTP 传输。
    return transport != "mcp"


def supports_fetch(name: str, transport: str) -> bool:
    provider = PROVIDERS.get(name)
    return bool(
        provider and provider.fetch and (name != OPEN_WEBSEARCH or uses_websearch_daemon(transport))
    )
