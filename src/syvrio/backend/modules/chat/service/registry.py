"""各集成共用的工具参数定义、执行流程与超时处理。"""

from __future__ import annotations

import inspect
import json
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextvars import copy_context
from functools import partial
from threading import Event, Thread
from typing import Callable

from syvrio.backend.modules.chat.models import ToolOutcome, ToolSpec

# 进程级复用线程池：每轮 ask 新建池又不关闭会累积空闲线程。
_EXECUTOR = ThreadPoolExecutor(max_workers=4)
# 网络线程池与每轮分批使用相同的并发上限。
PARALLEL_NETWORK_LIMIT = 8
_NETWORK_EXECUTOR = ThreadPoolExecutor(
    max_workers=PARALLEL_NETWORK_LIMIT,
    thread_name_prefix="syvrio-network",
)
PARALLEL_TOOLS = frozenset({"search", "fetch_web"})
MUTATING_WAIT_TIMEOUT = 5.0


class _ToolCancelled(Exception):
    """停止或撤销打断了仍在等待的工具调用。"""


def cancelled_tool() -> ToolOutcome:
    return ToolOutcome(False, "Cancelled by user before execution", "Tool cancelled")


def _interrupted_tool(name: str) -> ToolOutcome:
    return ToolOutcome(
        False,
        json.dumps({"error": "Cancelled by user"}, ensure_ascii=False),
        f"{name} cancelled",
    )


class ToolRegistry:
    mutating_wait_timeout: float = MUTATING_WAIT_TIMEOUT

    def __init__(self):
        self._tools: dict[str, ToolSpec] = {}
        self._executors = {"default": _EXECUTOR, "network": _NETWORK_EXECUTOR}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def schemas(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                },
            }
            for spec in self._tools.values()
        ]

    def execute(self, name: str, arguments: dict, *, cancel: Event | None = None) -> ToolOutcome:
        return self.start(name, arguments, cancel=cancel)()

    def start(
        self,
        name: str,
        arguments: dict,
        *,
        cancel: Event | None = None,
        shared_deadline: bool = False,
    ) -> Callable[[], ToolOutcome]:
        spec = self._tools.get(name)
        if spec is None:
            return lambda: ToolOutcome(
                ok=False,
                content=json.dumps({"error": f"未知工具：{name}"}, ensure_ascii=False),
                display=f"Unknown tool {name}",
            )
        started = time.monotonic()
        executor = self._executors.get(spec.executor, self._executors["default"])
        context = copy_context()
        finished: list[float] = []
        accepts_cancel = self._accepts_cancel(spec.handler)
        mutating = spec.mutating
        if spec.mutating_when is not None:
            try:
                mutating = bool(spec.mutating_when(arguments))
            except Exception:
                mutating = True
        if shared_deadline or cancel is not None or accepts_cancel:

            def run() -> ToolOutcome:
                try:
                    if cancel is not None and cancel.is_set():
                        return cancelled_tool()
                    if accepts_cancel:
                        return spec.handler(arguments, cancel=cancel)
                    return spec.handler(arguments)
                finally:
                    finished.append(time.monotonic())

            future = executor.submit(partial(context.run, run))
        else:
            future = executor.submit(partial(context.run, spec.handler), arguments)
        return lambda: self._finish(
            spec, future, started, shared_deadline, finished, cancel=cancel, mutating=mutating
        )

    @staticmethod
    def _accepts_cancel(handler: Callable) -> bool:
        try:
            parameters = inspect.signature(handler).parameters.values()
        except (TypeError, ValueError):
            return False
        return any(
            parameter.name == "cancel" or parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        )

    def _wait_mutating(
        self, future, cancel: Event | None
    ) -> tuple[str, ToolOutcome | Exception | None]:
        box: dict[str, object] = {}
        done = Event()

        def wait() -> None:
            try:
                box["value"] = future.result()
            except Exception as exc:
                box["error"] = exc
            finally:
                done.set()

        Thread(target=wait, daemon=True, name="syvrio-tool-wait").start()
        deadline = time.monotonic() + max(0.05, float(self.mutating_wait_timeout))
        while not done.wait(min(0.05, max(0.0, deadline - time.monotonic()))):
            if cancel is not None and cancel.is_set():
                return "timeout", None
            if time.monotonic() >= deadline:
                return "timeout", None
        if "error" in box:
            return "error", box["error"]  # type: ignore[return-value]
        return "ok", box.get("value")  # type: ignore[return-value]

    def _wait_result(self, future, timeout: float, cancel: Event) -> ToolOutcome:
        """等待工具结果，期间响应停止/撤销信号。"""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if cancel.is_set():
                raise _ToolCancelled
            if future.done():
                return future.result(timeout=0)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FutureTimeout
            try:
                return future.result(timeout=min(0.05, remaining))
            except FutureTimeout:
                if cancel.wait(min(0.01, max(0.0, deadline - time.monotonic()))):
                    raise _ToolCancelled from None

    def _finish(
        self,
        spec,
        future,
        started: float,
        shared_deadline: bool,
        finished: list[float],
        *,
        cancel: Event | None = None,
        mutating: bool | None = None,
    ) -> ToolOutcome:
        name = spec.name
        timeout = spec.timeout
        mutating = spec.mutating if mutating is None else mutating
        if shared_deadline:
            timeout = max(0.0, started + timeout - time.monotonic())
        try:
            outcome = (
                future.result(timeout=timeout)
                if cancel is None
                else self._wait_result(future, timeout, cancel)
            )
            if shared_deadline and finished[0] > started + spec.timeout:
                raise FutureTimeout
        except _ToolCancelled:
            if mutating and not future.cancel():
                # 写入工具不强行打断，给安全完成留出有界宽限期。
                status, value = self._wait_mutating(future, None)
                if status == "ok":
                    outcome = value
                elif status == "error":
                    exc = value
                    outcome = ToolOutcome(
                        ok=False,
                        content=json.dumps({"error": str(exc)}, ensure_ascii=False),
                        display=f"{name} failed: {exc}",
                    )
                else:
                    outcome = _interrupted_tool(name)
            else:
                future.cancel()
                outcome = _interrupted_tool(name)
        except FutureTimeout:
            cancelled = future.cancel()
            if mutating and not cancelled and not (cancel is not None and cancel.is_set()):
                status, value = self._wait_mutating(future, cancel)
                if status == "ok":
                    outcome = value
                elif status == "error":
                    exc = value
                    outcome = ToolOutcome(
                        ok=False,
                        content=json.dumps({"error": str(exc)}, ensure_ascii=False),
                        display=f"{name} failed: {exc}",
                    )
                else:
                    outcome = ToolOutcome(
                        ok=False,
                        content=json.dumps({"error": f"{name} 执行超时"}, ensure_ascii=False),
                        display=f"{name} timed out ({spec.timeout:.0f}s)",
                    )
            else:
                outcome = ToolOutcome(
                    ok=False,
                    content=json.dumps({"error": f"{name} 执行超时"}, ensure_ascii=False),
                    display=f"{name} timed out ({spec.timeout:.0f}s)",
                )
        except Exception as exc:
            outcome = ToolOutcome(
                ok=False,
                content=json.dumps({"error": str(exc)}, ensure_ascii=False),
                display=f"{name} failed: {exc}",
            )
        ended = finished[0] if finished else time.monotonic()
        if shared_deadline:
            ended = min(ended, started + spec.timeout)
        outcome.duration_ms = int((ended - started) * 1000)
        return outcome
