"""后台定时备份调度器。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import AbstractContextManager

from syvrio.backend.modules.vault import BackupService

from ...infra.observability.diagnostics import record_event

DEFAULT_POLL_INTERVAL = 30.0


class BackupScheduler:
    """在常驻进程后台周期检查定时备份计划，到期时借用后台准入槽执行热备。"""

    def __init__(
        self,
        backup: BackupService,
        work: Callable[[], AbstractContextManager[bool]],
        *,
        interval: float = DEFAULT_POLL_INTERVAL,
    ) -> None:
        self._backup = backup
        self._work = work
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="syvrio-backup-scheduler", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5)
        self._thread = None

    def _run(self) -> None:
        # 启动后立即检查一次（支持关机错过窗口后的启动补偿），随后按轮询间隔等待。
        while True:
            try:
                if self._backup.due():
                    with self._work() as admitted:
                        if admitted and not self._stop.is_set() and self._backup.due():
                            self._backup.run("scheduled")
            except Exception as exc:  # noqa: BLE001
                record_event("backup.scheduler_failed", exc)
            if self._stop.wait(self._interval):
                return
