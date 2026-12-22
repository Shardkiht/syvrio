from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.config import SearchConfig, read_api_key
from syvrio.backend.infra.persistence.paths import validate_paths, vault_paths
from syvrio.backend.modules.search.models import (
    SearchAttempt,
    SearchFailure,
    SearchOutcome,
    SearchQuery,
    SearchResult,
)
from syvrio.backend.modules.search.protocols import SearchProvider
from syvrio.backend.modules.search.service.attempts import SearchRun
from syvrio.backend.modules.search.service.base import (
    SearchArgumentError,
    normalize_search_providers,
    normalize_url,
)

from ..repo.cache import SearchCache
from ..repo.pauses import ProviderPauses
from ..repo.usage import ProviderUsage
from .providers.catalog import OPEN_WEBSEARCH, PROVIDERS
from .providers.open_websearch import OpenWebSearchProvider

SEARCH_STRATEGIES = ("auto", "compare", "strict")
MAX_SELECTED_PROVIDERS = 8


def _dedupe_failures(failures: Sequence[SearchFailure]) -> list[SearchFailure]:
    """按 (provider, kind, detail) 稳定去重，保留首次出现的顺序。"""
    seen: set[tuple[str, str, str]] = set()
    unique: list[SearchFailure] = []
    for failure in failures:
        key = (failure.provider, failure.kind, failure.detail)
        if key in seen:
            continue
        seen.add(key)
        unique.append(failure)
    return unique


def _build_optional_provider(name: str, api_key: str, config: SearchConfig) -> SearchProvider:
    if name == "anysearch":
        from .providers.anysearch import AnySearchProvider

        return AnySearchProvider(
            api_key,
            timeout=config.timeout,
            zone=config.anysearch_zone,
            language=config.anysearch_language,
        )
    if name == "parallel_mcp":
        from .providers.parallel_mcp import ParallelMcpProvider

        return ParallelMcpProvider(api_key, timeout=max(15.0, config.timeout))
    raise ValueError(ErrorMessage.UNKNOWN_OPTIONAL_SEARCH_PROVIDER.format(name))


def _build_external_provider(name: str, api_key: str, timeout: float) -> SearchProvider:
    # 延迟导入：未配置 Key 时不必加载这些模块。
    if name == "tavily":
        from .providers.tavily import TavilySearchProvider

        return TavilySearchProvider(api_key, timeout=timeout)
    if name == "exa":
        from .providers.exa import ExaSearchProvider

        return ExaSearchProvider(api_key, timeout=timeout)
    if name == "you":
        from .providers.you import YouSearchProvider

        return YouSearchProvider(api_key, timeout=timeout)
    if name == "zhihu":
        from .providers.zhihu import ZhihuSearchProvider

        return ZhihuSearchProvider(api_key, timeout=timeout)
    if name == "zhihu_global":
        from .providers.zhihu import ZhihuGlobalSearchProvider

        return ZhihuGlobalSearchProvider(api_key, timeout=timeout)
    raise ValueError(ErrorMessage.UNKNOWN_EXTERNAL_SEARCH_PROVIDER.format(name))


# 空结果与时效性查询的缓存短命 TTL；成功结果沿用配置的 cache_ttl。
EMPTY_RESULT_TTL = 300.0
FRESHNESS_TTL = 600.0
_FRESHNESS_WORDS = (
    "今天",
    "最新",
    "最近",
    "刚刚",
    "昨日",
    "昨天",
    "本周",
    "上周",
    "latest",
    "news",
    "today",
    "now",
    "breaking",
)


def _freshness_query(text: str, objective: str = "") -> bool:
    """只用于缓存寿命，不参与结果筛选或排序。"""
    lowered = f"{text}\n{objective}".lower()
    return any(word in lowered for word in _FRESHNESS_WORDS)


def query_variants(text: str, context_terms: Sequence[str] = ()) -> list[str]:
    """用会话上下文派生查询变体（确定性规则，不调用 LLM）。

    短人物名、英文账号、产品代号单独搜索常无有效结果；把上下文里的
    专有名词逐个追加，最多两个变体。原始拼写原样保留。
    """
    variants: list[str] = []
    lowered = text.lower()
    for term in context_terms:
        term = str(term).strip()
        if not term or term.lower() in lowered:
            continue
        variant = f"{text} {term}"
        if variant not in variants:
            variants.append(variant)
        if len(variants) == 2:
            break
    return variants


def _result_key(result: SearchResult) -> str:
    return normalize_url(result.url) or f"{result.title}\x00{result.snippet}"


def _merge_provider_results(
    batches: dict[str, dict[int, list[SearchResult]]], provider_order: Sequence[str]
) -> list[SearchResult]:
    """按 Provider 优先级逐轮交错，再以首次出现为准稳定去重。"""
    rows_by_provider: list[list[SearchResult]] = []
    for name in provider_order:
        rows: list[SearchResult] = []
        for _, batch in sorted(batches.get(name, {}).items()):
            rows.extend(batch)
        rows_by_provider.append(rows)
    interleaved: list[SearchResult] = []
    for index in range(max((len(rows) for rows in rows_by_provider), default=0)):
        for rows in rows_by_provider:
            if index < len(rows):
                interleaved.append(rows[index])
    return normalize_results(interleaved)


def build_registry(
    config: SearchConfig, read_key: Callable[[str], str] = read_api_key
) -> dict[str, SearchProvider]:
    registry: dict[str, SearchProvider] = {}
    for name in config.providers:
        if name == OPEN_WEBSEARCH:
            registry[name] = OpenWebSearchProvider(
                base_url=config.base_url,
                timeout=config.timeout,
                transport=config.transport,
                engines=config.engines,
                fetch_timeout=config.fetch_timeout,
            )
        elif (spec := PROVIDERS.get(name)) and spec.credential_name:
            key = read_key(spec.credential_name)
            if spec.optional_key:
                registry[name] = _build_optional_provider(name, key, config)
            elif key:
                registry[name] = _build_external_provider(name, key, config.timeout)
        elif name == "searxng":
            from .providers.searxng import SearxngProvider

            registry[name] = SearxngProvider(
                config.searxng_base_url, timeout=config.searxng_timeout
            )
    return registry


def build_search_router(
    config: SearchConfig,
    vault: Path | SyvrioPaths | None = None,
    read_key: Callable[[str], str] = read_api_key,
) -> "SearchRouter":
    cache = None
    pauses = None
    usage = None
    if vault is not None:
        paths = vault if isinstance(vault, SyvrioPaths) else vault_paths(vault)
        validate_paths(paths)
        if config.cache_ttl > 0:
            cache = SearchCache(paths, config.cache_ttl)
        pauses = ProviderPauses(paths)
        usage = ProviderUsage(paths)
    return SearchRouter(
        build_registry(config, read_key),
        order=config.providers,
        max_results=config.max_results,
        cache=cache,
        engines=config.engines,
        fallback_engines=config.fallback_engines,
        max_engines=config.max_engines,
        timeout_budget=config.timeout_budget,
        max_requests=config.max_requests,
        provider_pauses=pauses,
        usage=usage,
    )


class SearchRouter:
    """按配置顺序路由；失败时降级，结果统一在这里归一化和截断。

    上游引擎回退（bing 空结果/失败 → baidu → duckduckgo...）只对支持多引擎的
    provider 生效；Syvrio 的 SearchProvider 与上游搜索引擎是两层概念，不混用。
    """

    def __init__(
        self,
        registry: dict[str, SearchProvider],
        *,
        order: list[str] | None = None,
        max_results: int = 5,
        cache: SearchCache | None = None,
        engines: list[str] | tuple[str, ...] | None = None,
        fallback_engines: Sequence[str] | None = ("sogou", "baidu"),
        max_engines: int = 3,
        timeout_budget: float = 18.0,
        max_requests: int = 9,
        provider_pauses: ProviderPauses | None = None,
        usage: ProviderUsage | None = None,
    ):
        self.registry = registry
        self.order = list(dict.fromkeys(order or list(registry)))
        self.max_results = max(1, max_results)
        self.cache = cache
        self.engines = tuple(engines or ())
        self.fallback_engines = tuple(fallback_engines or ())
        self.max_engines = max(1, max_engines)
        self.timeout_budget = timeout_budget
        # 单次 search() 的跨 Provider 请求次数上限：默认 9 恰好容纳
        # 单 Provider 的最坏情况（3 个引擎槽位 × 原始查询 + 2 个变体）。
        self.max_requests = max(1, max_requests)
        self.provider_pauses = provider_pauses
        self.usage = usage

    def search(self, query: SearchQuery) -> SearchOutcome:
        text = query.query.strip()
        if not text:
            raise ValueError(ErrorMessage.SEARCH_QUERY_CANNOT_BE_EMPTY)
        objective = query.objective.strip()
        limit = max(1, min(query.limit or self.max_results, 15))
        strategy = (query.strategy or "auto").strip().lower()
        if strategy not in SEARCH_STRATEGIES:
            raise SearchArgumentError(
                "strategy", ErrorMessage.UNSUPPORTED_SEARCH_STRATEGY.format(strategy)
            )
        requested = normalize_search_providers(query.providers, limit=MAX_SELECTED_PROVIDERS)
        enabled = [name for name in self.order if name in self.registry]
        if strategy == "strict" and not requested:
            raise SearchArgumentError(
                "providers", ErrorMessage.STRICT_STRATEGY_REQUIRES_AT_LEAST_ONE_PROVIDER
            )
        selection_failures = [
            SearchFailure(name, "unavailable", "Search provider is not enabled or registered.")
            for name in requested
            if name not in enabled
        ]
        names = [name for name in requested if name in enabled]
        if strategy != "strict":
            names.extend(name for name in enabled if name not in requested)
        if strategy == "strict" and not names:
            return SearchOutcome(
                failed=selection_failures,
                hint="strict 指定的 Provider 均未启用或未注册。",
                strategy=strategy,
            )
        if query.engines:
            unsupported = {
                name
                for name in names
                if name in self.registry and "engines" not in self.registry[name].capabilities
            }
            eligible = [name for name in names if name not in unsupported]
            selection_failures.extend(
                SearchFailure(name, "unsupported_engine", "该搜索服务不支持指定上游引擎")
                for name in names
                if name in unsupported and (name in requested or not eligible)
            )
            if not eligible:
                return SearchOutcome(
                    failed=selection_failures,
                    hint="没有可指定上游引擎的搜索服务。请省略 search_engine 或启用支持该选择的服务。",
                    strategy=strategy,
                    verification="incomplete" if strategy == "compare" else "",
                )
            names = eligible
        # 缓存必须区分实际使用的上游引擎，否则改配置后会命中旧引擎的结果。
        engines = tuple(query.engines) or self.engines
        # 上游多拉用于降低去重损耗；后续请求只用于失败、空结果或数量不足时补足。
        fetch_limit = min(30, max(10, limit * 3))
        cache_key = self._cache_key(
            text,
            limit,
            query.lang,
            query.freshness,
            names,
            engines,
            query,
            strategy,
            requested,
        )
        if self.cache is not None:
            cached = self.cache.get_record(cache_key)
            if cached is not None:
                # 缓存命中没有调用上游，本轮不再报告历史额度告警。
                cached_failures = [item for item in cached.failed if item.kind != "quota"]
                results = cached.results
                hint = "" if results else "未找到相关结果。"
                if cached.strategy == "compare":
                    hint = f"{hint} {self._compare_note(cached.verification, cached.contributors, cached_failures)}".strip()
                return SearchOutcome(
                    results=results,
                    provider=cached.provider,
                    cached=True,
                    hint=hint,
                    failed=_dedupe_failures([*selection_failures, *cached_failures]),
                    attempted=cached.attempted,
                    strategy=cached.strategy,
                    verification=cached.verification,
                )

        failures = list(selection_failures)
        batches: dict[str, dict[int, list[SearchResult]]] = {}
        attempts: list[SearchAttempt] = []
        variants = query_variants(text, query.context_terms) if not query.engines else []
        for name in names:
            provider = self.registry.get(name)
            if provider is None:
                failures.append(SearchFailure(name, "unavailable", "未注册的搜索 provider"))
                continue
            spec = PROVIDERS.get(name)
            query_style = spec.query_style if spec is not None else "keyword"
            # 自然语言型供应商已有完整 objective 时不再用上下文派生重复请求；
            # 未被使用的变体留给后续仍支持变体的供应商。
            use_variants = not (query_style == "natural" and objective)
            if query.engines:
                slots = (query.engines,)
            elif "engines" in provider.capabilities:
                slots = self._engine_slots(engines)
            else:
                slots = ((),)
            for index, slot in enumerate(slots):
                phrases = [text, *variants] if index == 0 and use_variants else [text]
                for phrase in phrases:
                    attempts.append(
                        SearchAttempt(
                            name,
                            provider,
                            SearchQuery(
                                phrase,
                                limit=fetch_limit,
                                lang=query.lang,
                                freshness=query.freshness,
                                engines=slot,
                                context_terms=query.context_terms,
                                objective=objective,
                            ),
                            index,
                        )
                    )
            if use_variants:
                variants = []

        run = SearchRun(
            attempts,
            self.timeout_budget,
            self.max_requests,
            self.provider_pauses,
            failures,
            self.usage,
        )
        attempt_indices = {id(attempt): index for index, attempt in enumerate(attempts)}
        successful: list[str] = []
        unique_keys: set[str] = set()
        with closing(run.results()) as responses:
            for attempt, raw in responses:
                results = normalize_results(raw)
                for result in results:
                    if not result.engine and len(attempt.query.engines) == 1:
                        result.engine = attempt.query.engines[0]
                if not results:
                    continue
                batches.setdefault(attempt.name, {})[attempt_indices[id(attempt)]] = results
                unique_keys.update(_result_key(result) for result in results)
                if attempt.name not in successful:
                    successful.append(attempt.name)
                if run.timed_out or len(unique_keys) < limit:
                    continue
                if strategy == "compare" and len(successful) < 2:
                    run.skip_provider(attempt.name)
                    continue
                break

        contributors = [name for name in names if name in successful]
        outcome = self._final_outcome(
            failures,
            batches,
            names,
            limit,
            cache_key,
            name_hint=contributors[-1] if contributors else (names[-1] if names else ""),
            budget_exhausted=run.budget_exhausted,
            timed_out=run.timed_out,
            attempted=run.attempted,
            strategy=strategy,
            contributors=contributors,
            freshness=_freshness_query(text, objective),
        )
        if strategy == "compare":
            return self._with_compare_hint(outcome, contributors, failures)
        return outcome

    def _compare_note(
        self,
        verification: str,
        contributors: Sequence[str],
        failures: Sequence[SearchFailure],
    ) -> str:
        """compare 必须如实说明是否真正完成多源检索，不把单源结果说成交叉验证。"""
        if verification == "complete":
            count = len(dict.fromkeys(contributors))
            return (
                f"交叉验证：已合并 {count} 家 Provider 的结果；同一页面被多家返回不构成独立证据。"
            )
        count = len(dict.fromkeys(contributors))
        kinds = sorted({item.kind for item in failures})
        suffix = f"（失败类型：{', '.join(kinds)}）" if kinds else ""
        return f"交叉验证未完成：仅 {count} 家 Provider 返回结果{suffix}。"

    def _with_compare_hint(
        self,
        outcome: SearchOutcome,
        successful: list[str],
        failures: list[SearchFailure],
    ) -> SearchOutcome:
        outcome.verification = "complete" if len(successful) >= 2 else "incomplete"
        note = self._compare_note(outcome.verification, successful, failures)
        outcome.hint = f"{outcome.hint} {note}".strip()
        return outcome

    def _final_outcome(
        self,
        failures: list[SearchFailure],
        batches: dict[str, dict[int, list[SearchResult]]],
        provider_order: Sequence[str],
        limit: int,
        cache_key: str,
        name_hint: str = "",
        budget_exhausted: bool = False,
        timed_out: bool = False,
        attempted: list[str] | None = None,
        strategy: str = "auto",
        contributors: list[str] | None = None,
        freshness: bool = False,
    ) -> SearchOutcome:
        failures = _dedupe_failures(failures)
        merged = _merge_provider_results(batches, provider_order)[:limit]
        truncated = budget_exhausted or timed_out
        contributors = list(dict.fromkeys(contributors or []))
        verification = ""
        if strategy == "compare":
            verification = "complete" if len(contributors) >= 2 else "incomplete"
        truncation_hint = ""
        if budget_exhausted:
            truncation_hint = "已达到单次搜索的请求次数上限，以下为当前候选。"
        elif timed_out:
            truncation_hint = "搜索总超时预算已用尽，以下为当前候选。"
        if merged:
            if not truncated:
                self._cache_put(
                    cache_key,
                    merged,
                    name_hint,
                    short=freshness,
                    strategy=strategy,
                    attempted=attempted,
                    contributors=contributors,
                    verification=verification,
                    failures=failures,
                )
            return SearchOutcome(
                results=merged,
                provider=name_hint,
                failed=failures,
                hint=truncation_hint,
                attempted=list(attempted or []),
                strategy=strategy,
                verification=verification,
            )
        if self.cache is not None and not failures and not truncated:
            # 真正的零命中（没有任何上游失败）才短 TTL 缓存；失败导致的空
            # 永不入缓存，否则验证码/限流期间会一直拿到空。
            self.cache.set(
                cache_key,
                [],
                name_hint,
                ttl=EMPTY_RESULT_TTL,
                strategy=strategy,
                attempted=list(attempted or []),
                contributors=contributors,
                verification=verification,
            )
        if failures and all(
            failure.kind
            in (
                "timeout",
                "network",
                "rate_limit",
                "unavailable",
                "bad_response",
                "auth",
                "quota",
                "budget_exhausted",
            )
            for failure in failures
        ):
            hint = "所有搜索引擎均失败。"
        else:
            hint = "未找到相关结果。"
        if any(failure.kind == "auth" for failure in failures):
            hint += " 存在鉴权失败：请在 syvrio setup 中检查该厂商保存的 API Key。"
        if any(failure.kind == "budget_exhausted" for failure in failures):
            hint += " 已达到单次搜索的请求次数上限。"
        if any(
            failure.provider == "searxng" and "settings.yml" in failure.detail
            for failure in failures
        ):
            hint += " SearXNG 返回 403：请确认实例已在 settings.yml 的 search.formats 中启用 json。"
        if any(failure.provider == "searxng" and failure.kind == "network" for failure in failures):
            hint += " 请确认 SearXNG 实例已启动且 searxng_base_url 可达。"
        if any(
            "open-websearch" in failure.detail or "daemon" in failure.detail for failure in failures
        ):
            hint += " 请确认 open-websearch 已启动：npx open-websearch@latest serve"
        return SearchOutcome(
            failed=failures,
            hint=hint,
            attempted=list(attempted or []),
            strategy=strategy,
        )

    def _cache_put(
        self,
        cache_key: str,
        results: list[SearchResult],
        name: str,
        short: bool = False,
        *,
        strategy: str = "auto",
        attempted: list[str] | None = None,
        contributors: list[str] | None = None,
        verification: str = "",
        failures: list[SearchFailure] | None = None,
    ) -> None:
        if self.cache is None or not results:
            return
        metadata = {
            "strategy": strategy,
            "attempted": list(attempted or []),
            "contributors": list(contributors or []),
            "verification": verification,
            "failed": list(failures or []),
        }
        if short:
            self.cache.set(cache_key, results, name, ttl=FRESHNESS_TTL, **metadata)
        else:
            self.cache.set(cache_key, results, name, **metadata)

    def _engine_slots(self, default_engines: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
        """自动搜索的引擎尝试序列；显式指定引擎时不进入本方法（保持用户语义）。"""
        if default_engines:
            ordered = list(default_engines)
            ordered += [item for item in self.fallback_engines if item not in ordered]
            slots = [(item,) for item in ordered[: self.max_engines]]
        else:
            # 未配置首选引擎：首个请求交给 daemon 默认引擎，再按候补序列降级。
            slots = [()] + [
                (item,) for item in self.fallback_engines[: max(0, self.max_engines - 1)]
            ]
        if not slots:
            slots = [()]
        return tuple(slots)

    def _cache_key(
        self,
        text: str,
        limit: int,
        lang: str | None,
        freshness: str | None,
        names: list[str],
        engines: tuple[str, ...],
        query: SearchQuery,
        strategy: str = "auto",
        requested: tuple[str, ...] = (),
    ) -> str:
        # context（保留顺序，影响变体生成）、auto/explicit 引擎策略、回退
        # 序列与预算、Provider 选择策略都参与键；任一变化即视为新查询。
        engine_strategy = "explicit" if query.engines else "auto"
        context_sig = "\x1e".join(term.strip() for term in query.context_terms if term.strip())
        objective = query.objective.strip()
        raw = "\x1f".join(
            [
                "search-v11",
                text,
                hashlib.sha256(objective.encode("utf-8")).hexdigest(),
                str(limit),
                lang or "",
                freshness or "",
                strategy,
                engine_strategy,
                ",".join(requested),
                context_sig,
                str(self.max_engines),
                ",".join(self.fallback_engines),
                f"{self.timeout_budget:g}",
                str(self.max_requests),
                *engines,
                *names,
            ]
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def normalize_results(results: list[SearchResult]) -> list[SearchResult]:
    """URL 规范化 + 请求内去重；不在这里截断，候选量由上游 fetch_limit 决定。"""
    seen: set[str] = set()
    normalized: list[SearchResult] = []
    for result in results:
        key = _result_key(result)
        url = normalize_url(result.url)
        if key in seen:
            continue
        seen.add(key)
        normalized.append(
            SearchResult(
                title=result.title,
                url=url,
                snippet=result.snippet,
                published=result.published,
                provider=result.provider,
                engine=result.engine,
            )
        )
    return normalized
