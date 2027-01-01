"""轻量后台周期任务调度器：按间隔轮询到期任务，借用准入闸门执行并支持优雅停机。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import AbstractContextManager

from ..observability.diagnostics import record_event

DEFAULT_POLL_INTERVAL = 30.0


class PeriodicTask:
    """通用守护线程周期任务，不含具体业务逻辑。"""

    def __init__(
        self,
        *,
        name: str,
        due: Callable[[], bool],
        run: Callable[[], None],
        work: Callable[[], AbstractContextManager[bool]],
        error_event: str,
        interval: float = DEFAULT_POLL_INTERVAL,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        self._name = name
        self._due = due
        self._run_task = run
        self._work = work
        self._error_event = error_event
        self._interval = interval
        self._on_error = on_error
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name=self._name, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5)
        self._thread = None

    def _loop(self) -> None:
        # 启动后立即检查一次（支持关机错过窗口后的启动补偿），随后按轮询间隔等待。
        while True:
            try:
                if self._due():
                    with self._work() as admitted:
                        if admitted and not self._stop.is_set() and self._due():
                            self._run_task()
            except Exception as exc:  # noqa: BLE001
                record_event(self._error_event, exc)
                if self._on_error is not None:
                    try:
                        self._on_error(exc)
                    except Exception as hook_exc:  # noqa: BLE001 - 提示钩子失败不能拖垮调度线程
                        record_event(self._error_event, hook_exc)
            if self._stop.wait(self._interval):
                return
