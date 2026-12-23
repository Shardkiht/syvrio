"""对一次搜索的上游请求分批错峰调度，并限制并发数。"""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import replace
from threading import BoundedSemaphore

from syvrio.backend.modules.search.models import (
    ProviderError,
    SearchAttempt,
    SearchFailure,
    SearchResult,
)

from ..repo.pauses import ProviderPauses, paused_failure, provider_failure
from ..repo.usage import ProviderUsage
from .providers.catalog import CLOUD_PROVIDERS

MAX_IN_FLIGHT = 4
# 每次最多只允许并发调用 2 家云端/付费供应商，按优先级顺序执行；结果不足或失败才继续后续供应商。
MAX_CLOUD_IN_FLIGHT = 2
HEDGE_DELAY = 1.5
_PROCESS_LIMIT = 16
_POOL = ThreadPoolExecutor(max_workers=_PROCESS_LIMIT, thread_name_prefix="search-upstream")
_SLOTS = BoundedSemaphore(_PROCESS_LIMIT)


def count_upstream(usage: ProviderUsage | None, provider: str, kind: str) -> None:
    """只统计云端供应商真实发出的上游请求；本地与自托管供应商不计。"""
    if usage is not None and provider in CLOUD_PROVIDERS:
        usage.note(provider, kind)


def _request(
    attempt: SearchAttempt,
    timeout: float,
    pauses: ProviderPauses | None,
    usage: ProviderUsage | None = None,
) -> tuple[list[SearchResult], list[SearchFailure], bool]:
    try:
        results = attempt.provider.search(replace(attempt.query, timeout=timeout))
    except ProviderError as exc:
        count_upstream(usage, attempt.name, "search")
        return [], [provider_failure(attempt.name, exc, pauses)], False
    except Exception as exc:
        count_upstream(usage, attempt.name, "search")
        return [], [SearchFailure(attempt.name, "unavailable", str(exc))], False
    count_upstream(usage, attempt.name, "search")
    return results, list(getattr(attempt.provider, "last_partial_failures", ()) or ()), True


class SearchRun:
    def __init__(
        self,
        attempts: list[SearchAttempt],
        timeout: float,
        max_requests: int,
        pauses: ProviderPauses | None,
        failures: list[SearchFailure],
        usage: ProviderUsage | None = None,
    ) -> None:
        self.pending = attempts
        self.deadline = time.perf_counter() + timeout
        self.max_requests = max_requests
        self.pauses = pauses
        self.failures = failures
        self.usage = usage
        self.attempted: list[str] = []
        self.timed_out = False
        self.budget_exhausted = False

    def skip_provider(self, name: str) -> None:
        self.pending[:] = [attempt for attempt in self.pending if attempt.name != name]

    def _next_dispatch_index(self, active: dict[Future, SearchAttempt]) -> int | None:
        if not self.pending:
            return None
        active_names = {attempt.name for attempt in active.values()}
        # 按优先级优先调度其他空闲供应商，再考虑向已在处理请求的供应商追加查询变体。
        index = next(
            (i for i, item in enumerate(self.pending) if item.name not in active_names),
            0,
        )
        candidate = self.pending[index]
        if candidate.name in CLOUD_PROVIDERS and candidate.name not in active_names:
            active_cloud = {name for name in active_names if name in CLOUD_PROVIDERS}
            if len(active_cloud) >= MAX_CLOUD_IN_FLIGHT:
                return None
        return index

    def results(self) -> Iterator[tuple[SearchAttempt, list[SearchResult]]]:
        active: dict[Future, SearchAttempt] = {}
        sent = 0
        width = 1
        hedge_at: float | None = None
        last_name = self.pending[0].name if self.pending else ""
        try:
            while active or self.pending:
                remaining = self.deadline - time.perf_counter()
                if remaining <= 0:
                    self.timed_out = True
                    self.failures.append(
                        SearchFailure(last_name, "timeout", "搜索总超时预算已用尽")
                    )
                    return
                if (
                    active
                    and width < MAX_IN_FLIGHT
                    and hedge_at is not None
                    and time.perf_counter() >= hedge_at
                    and not any(future.done() for future in active)
                    and self._next_dispatch_index(active) is not None
                ):
                    width += 1
                    hedge_at = time.perf_counter() + HEDGE_DELAY if width < MAX_IN_FLIGHT else None
                while len(active) < width and self.pending and sent < self.max_requests:
                    if any(future.done() for future in active):
                        break
                    index = self._next_dispatch_index(active)
                    if index is None:
                        break
                    if not _SLOTS.acquire(blocking=False):
                        break
                    attempt = self.pending.pop(index)
                    last_name = attempt.name
                    remaining = self.deadline - time.perf_counter()
                    if remaining <= 0:
                        _SLOTS.release()
                        self.pending.insert(index, attempt)
                        break
                    try:
                        failure = paused_failure(attempt.name, self.pauses)
                        if failure:
                            self.failures.append(failure)
                            self.skip_provider(attempt.name)
                            _SLOTS.release()
                            continue
                        future = _POOL.submit(
                            _request,
                            attempt,
                            round(max(remaining, 0.05), 3),
                            self.pauses,
                            self.usage,
                        )
                    except BaseException:
                        _SLOTS.release()
                        raise
                    future.add_done_callback(lambda _: _SLOTS.release())
                    active[future] = attempt
                    sent += 1
                    if attempt.name not in self.attempted:
                        self.attempted.append(attempt.name)
                    if width < MAX_IN_FLIGHT and hedge_at is None:
                        hedge_at = time.perf_counter() + HEDGE_DELAY

                if not active:
                    if not self.pending:
                        return
                    if sent >= self.max_requests:
                        self.budget_exhausted = True
                        self.failures.append(
                            SearchFailure(
                                self.pending[0].name,
                                "budget_exhausted",
                                "单次搜索请求次数预算已用尽",
                            )
                        )
                        return
                    time.sleep(min(0.025, max(0.0, remaining)))
                    continue
                timeout = max(0.0, self.deadline - time.perf_counter())
                if (
                    width < MAX_IN_FLIGHT
                    and hedge_at is not None
                    and sent < self.max_requests
                    and self._next_dispatch_index(active) is not None
                ):
                    timeout = min(timeout, max(0.0, hedge_at - time.perf_counter()))
                done, _ = wait(active, timeout=timeout, return_when=FIRST_COMPLETED)
                if not done:
                    continue
                self.timed_out = time.perf_counter() >= self.deadline
                # 同批已结束请求的错误先全部收集，避免较早返回的成功结果遮住额度告警。
                completed = []
                for future in [item for item in active if item in done]:
                    attempt = active.pop(future)
                    results, failures, ok = future.result()
                    self.failures.extend(failures)
                    if not ok:
                        if any(f.kind == "quota" for f in failures):
                            self.skip_provider(attempt.name)
                        else:
                            self.pending[:] = [
                                item
                                for item in self.pending
                                if (item.name, item.engine_slot)
                                != (attempt.name, attempt.engine_slot)
                            ]
                    completed.append((attempt, results))
                yield from completed
                if not active:
                    hedge_at = None
                if self.timed_out:
                    self.failures.append(
                        SearchFailure(last_name, "timeout", "搜索总超时预算已用尽")
                    )
                    return
        finally:
            for future in active:
                future.cancel()
