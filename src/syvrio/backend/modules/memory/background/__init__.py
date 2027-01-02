"""常驻服务管理的记忆任务，模型调用在 Vault 写锁之外执行。"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from typing import Literal

from syvrio.backend.modules.memory.models import JobKey
from syvrio.backend.modules.memory.repo.jobs import list_jobs, pending_title_ids, read_job, save_job
from syvrio.backend.modules.sessions import Session, SessionGateway

from ....infra.config import write_config
from ....infra.observability.diagnostics import record_event
from ....infra.persistence.database import transaction
from . import context_fill, distillation, titles
from .dream import Dream
from .maintenance import Maintenance
from .model import failure_message
from .schedule import DreamSchedule

MAX_JOB_FAILURES = 6
_DEFAULT_MAX_JOB_FAILURES = MAX_JOB_FAILURES
STOP_TIMEOUT_SECONDS = 10.0


class BackgroundMemory:
    MAX_JOB_FAILURES: int = _DEFAULT_MAX_JOB_FAILURES
    stop_timeout: float = STOP_TIMEOUT_SECONDS

    def __init__(
        self,
        service,
        session_busy: Callable[[str], bool] | None = None,
        *,
        sessions: SessionGateway,
        work: Callable[[], AbstractContextManager[bool]] = lambda: nullcontext(True),
    ):
        self._work_slot = work
        self.service = service
        self.sessions = sessions
        self.busy = session_busy or (lambda session_id: False)
        self.live_session: Callable[[str], Session | None] = lambda session_id: None
        self.dream = Dream(service)
        self.schedule = DreamSchedule(service, self.dream)
        self.maintenance = Maintenance(service)
        self._lock = threading.Lock()
        self.max_job_failures: int | None = None
        self._stop: threading.Event | None = None
        self._signals = {
            name: threading.Event()
            for name in ("distillation", "context", "dream", "title", "maintenance")
        }
        self._threads: list[threading.Thread] = []
        # 在 Vault 写锁内修改，模型调用的准入阶段也遵循这一约定。
        self._working_sessions: dict[str, str] = {}

    def session_job(self, session_id: str) -> str | None:
        with transaction(self.service.paths):
            return next(
                (lane for lane, sid in self._working_sessions.items() if sid == session_id), None
            )

    def start(self) -> None:
        with self._lock:
            if self._stop is not None:
                return
            self.maintenance.schedule_first_run()
            stop = self._stop = threading.Event()
            self._threads = [
                threading.Thread(
                    target=self._work, args=(lane, stop), name=f"syvrio-{lane}", daemon=True
                )
                for lane in self._signals
            ]
            for thread in self._threads:
                thread.start()

    def stop(self, *, timeout: float | None = None) -> None:
        with self._lock:
            if self._stop is None:
                return
            self._stop.set()
            self.wake()
            limit = self.stop_timeout if timeout is None else float(timeout)
            deadline = time.monotonic() + max(0.0, limit)
            for thread in self._threads:
                remaining = max(0.0, deadline - time.monotonic())
                thread.join(remaining)
                if thread.is_alive():
                    logging.getLogger(__name__).warning(
                        "Background thread %s did not stop within %.1fs", thread.name, limit
                    )
            self._threads.clear()
            self._stop = None

    def wake(self) -> None:
        for signal in self._signals.values():
            signal.set()

    def request_distillation(self, session_id: str, through: str | None = None) -> None:
        if not self.service.config.distillation.enabled:
            return
        distillation.request(self.sessions, session_id, through)
        self._signals["distillation"].set()

    def request_dream(self, *, retry_now: bool = False) -> str:
        job_id = self.dream.request(retry_now=retry_now)
        self._signals["dream"].set()
        return job_id

    def request_title(self, session_id: str) -> None:
        titles.request(self.sessions, session_id)
        self._signals["title"].set()

    def request_maintenance(self) -> dict:
        status = self.maintenance.request()
        self._signals["maintenance"].set()
        return status

    def pending_titles(self, session_ids: list[str]) -> set[str]:
        return pending_title_ids(self.service.paths, session_ids)

    def distillation_status(self) -> dict:
        now = time.time()
        paths = list_jobs(self.service.paths, "distillation")
        queued = 0
        failed = 0
        max_failures = 0
        next_retry_at: float | None = None
        last_error: str | None = None
        last_message: str | None = None
        for path in paths:
            job = read_job(path)
            if not job:
                continue
            queued += 1
            failures = int(job.get("failures", 0) or 0)
            if failures > 0:
                failed += 1
                max_failures = max(max_failures, failures)
                if job.get("error") or job.get("message"):
                    last_error = str(job["error"]) if job.get("error") else None
                    last_message = str(job["message"]) if job.get("message") else None
                retry_at = float(job.get("retry_at", 0) or 0)
                if retry_at > now and (next_retry_at is None or retry_at < next_retry_at):
                    next_retry_at = retry_at
        with transaction(self.service.paths, write=False):
            active_session = self._working_sessions.get("distillation")
        if active_session:
            state = "running"
        elif failed > 0 and (next_retry_at is not None or queued == failed):
            state = "failed"
        elif queued > 0:
            state = "queued"
        else:
            state = "idle"
        return {
            "state": state,
            "enabled": self.service.config.distillation.enabled,
            "queued": queued,
            "failed": failed,
            "max_failures": max_failures,
            "next_retry_at": next_retry_at,
            "error": last_error,
            "message": last_message,
        }

    def retry_failed_distillation(self) -> dict:
        changed = False
        for path in list_jobs(self.service.paths, "distillation"):
            with transaction(self.service.paths):
                job = read_job(path)
                if job and (
                    job.get("retry_at", 0) > 0
                    or job.get("state") == "failed"
                    or int(job.get("failures", 0) or 0) > 0
                    or job.get("error")
                    or job.get("message")
                ):
                    for field in ("state", "failures", "retry_at", "error", "message"):
                        job.pop(field, None)
                    save_job(path, job)
                    changed = True
        if changed:
            self._signals["distillation"].set()
        return self.distillation_status()

    def status(self) -> dict:
        dream = self.dream_status()
        raw_error = dream.get("error")
        if raw_error and raw_error not in (
            "ValidationError",
            "TimeoutError",
            "DreamOutputTruncated",
            "RateLimitError",
        ):
            dream["error"] = "DreamError"
        maintenance = {
            **self.maintenance.status(),
            "enabled": self.service.config.maintenance.enabled,
            "interval_hours": self.service.config.maintenance.interval_hours,
            "pending_count": self.service.maintenance_reviews.pending_count(),
        }
        return {
            "dream": dream,
            "maintenance": maintenance,
            "distillation": self.distillation_status(),
        }

    def dream_status(self) -> dict:
        status = self.dream.status(live=True)
        state = status["state"]
        budget = self.service.config.chat.default_budget
        pause_reason = None
        if not budget:
            pause_reason = "budget_disabled"
        elif state == "paused":
            if status.get("error") == "DreamOutputTruncated":
                pause_reason = "output_limit"
            else:
                pause_reason = "budget_exhausted"
        return {
            **status,
            "pause_reason": pause_reason,
            "can_run": (
                status.get("retry_at", 0) > time.time()
                if state == "queued"
                else bool(budget) and state != "running"
            ),
            "enabled": self.service.config.chat.auto_reflect,
            "interval_hours": self.service.config.chat.dream_auto_interval_hours,
            "next_at": self.schedule.next_at(),
        }

    def update_schedule(
        self,
        task: Literal["dream", "maintenance", "distillation"],
        *,
        enabled: bool | None = None,
        interval_hours: float | None = None,
        next_at: float | None = None,
    ) -> dict:
        """在线修改后台记忆任务的自动开关、运行周期与下次开始时间，并按需写回 memory.toml。"""
        config = self.service.config
        if enabled is not None or interval_hours is not None:
            with config._update_lock:
                prev_dream = (config.chat.auto_reflect, config.chat.dream_auto_interval_hours)
                prev_maint = (config.maintenance.enabled, config.maintenance.interval_hours)
                prev_dist = config.distillation.enabled
                try:
                    if task == "dream":
                        if enabled is not None:
                            config.chat.auto_reflect = enabled
                        if interval_hours is not None:
                            config.chat.dream_auto_interval_hours = float(interval_hours)
                    elif task == "maintenance":
                        if enabled is not None:
                            config.maintenance.enabled = enabled
                        if interval_hours is not None:
                            config.maintenance.interval_hours = float(interval_hours)
                    elif task == "distillation":
                        if enabled is not None:
                            config.distillation.enabled = enabled
                    config_file = self.service.paths.config_file
                    if config_file is not None:
                        write_config(config_file, config)
                except Exception:
                    config.chat.auto_reflect, config.chat.dream_auto_interval_hours = prev_dream
                    config.maintenance.enabled, config.maintenance.interval_hours = prev_maint
                    config.distillation.enabled = prev_dist
                    raise
        if task == "dream":
            self.schedule.reschedule(next_at=next_at)
        elif task == "maintenance":
            self.maintenance.reschedule(next_at=next_at)
        self.wake()
        return self.status()

    def _discover(self, stop: threading.Event) -> None:
        if not self.service.config.distillation.enabled:
            return
        for session_id in self.sessions.pending_sessions():
            if stop.is_set():
                return
            try:
                self.request_distillation(session_id)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                record_event("catchup.failed", exc)

    def _work(self, lane: str, stop: threading.Event) -> None:
        discover = lane == "distillation"
        signal = self._signals[lane]
        while not stop.is_set():
            signal.clear()
            progressed = False
            try:
                if discover:
                    with self._work_slot() as admitted:
                        if admitted:
                            self._discover(stop)
                            discover = False
                if lane == "maintenance":
                    if self.maintenance.due(time.time()):
                        with self._work_slot() as admitted:
                            if admitted:
                                progressed = self.maintenance.tick(stop)
                elif lane == "dream":
                    if self.service.config.chat.auto_reflect and self.schedule.due():
                        with self._work_slot() as admitted:
                            if admitted:
                                self.schedule.tick()
                    if self.dream.due() and not stop.is_set():
                        with self._work_slot() as admitted:
                            if admitted:
                                job = self.dream.status()
                                try:
                                    self.dream.step(stop)
                                except Exception as exc:
                                    if not stop.is_set():
                                        self.dream.failed(exc, job["id"], job["generation"])
                                        record_event("reflection.failed", exc)
                                progressed = True
                else:
                    if lane == "distillation" and not self.service.config.distillation.enabled:
                        pass
                    else:
                        for path in list_jobs(self.service.paths, lane):
                            if stop.is_set():
                                break
                            try:
                                progressed |= self._step_job(lane, path, stop)
                            except (OSError, ValueError, KeyError, TypeError) as exc:
                                record_event("catchup.failed", exc)
            except Exception as exc:
                record_event("reflection.failed" if lane == "dream" else "catchup.failed", exc)
            if not progressed and not stop.is_set():
                signal.wait(2.0)

    def _step_job(self, lane: str, path: JobKey, stop: threading.Event) -> bool:
        with self._work_slot() as admitted:
            return self._run_job(lane, path, stop) if admitted else False

    def _job_failure_limit(self) -> int:
        if self.max_job_failures is not None:
            return int(self.max_job_failures)
        configured = int(self.MAX_JOB_FAILURES)
        if (
            configured == _DEFAULT_MAX_JOB_FAILURES
            and MAX_JOB_FAILURES != _DEFAULT_MAX_JOB_FAILURES
        ):
            return int(MAX_JOB_FAILURES)
        return configured

    def _run_job(self, lane: str, path: JobKey, stop: threading.Event) -> bool:
        with transaction(self.service.paths):
            job = read_job(path)
            if not job or job.get("retry_at", 0) > time.time() or job.get("state") == "failed":
                return False
            if lane == "context":
                entry = self.service.store.find(job["id"])
                session_id = entry.source_session_id if entry else None
            else:
                session_id = job["id"]
            if session_id:
                # 后台任务只打开活动会话，查找任务和证据时均跳过归档。
                if not self.sessions.exists(session_id):
                    save_job(path, None)
                    return True
                self._working_sessions[lane] = session_id
        try:
            if lane == "title":
                return titles.process(self.service, self.sessions, path, stop, self.live_session)
            if lane == "context":
                context_fill.fill(self.service, path, stop)
                return True
            return distillation.process(self.service, self.sessions, path, self.busy, stop)
        except Exception as exc:
            record_event("catchup.failed", exc)
            if stop.is_set():
                return False
            with transaction(self.service.paths):
                current = read_job(path)
                matched = (
                    bool(current and current.get("id") == job.get("id"))
                    if lane == "distillation"
                    else current == job
                )
                if matched:
                    # 蒸馏执行期间新消息只推进 through，不应让本次失败被跳过或覆盖最新游标。
                    base = current if lane == "distillation" else job
                    failures = int(base.get("failures", 0) or 0) + 1
                    limit = self._job_failure_limit()
                    stage = {
                        "title": "Chat title generation",
                        "context": "Context fill",
                        "distillation": "Memory distillation",
                    }.get(lane, "Background task")
                    if failures >= limit:
                        base.update(
                            failures=failures,
                            error=type(exc).__name__,
                            message=failure_message(exc, stage),
                            retry_at=0,
                            state="failed",
                        )
                        save_job(path, base)
                        logging.getLogger(__name__).warning(
                            "Background %s job %s stopped after %d failures",
                            lane,
                            base.get("id", "?"),
                            failures,
                        )
                    else:
                        base.update(
                            failures=failures,
                            error=type(exc).__name__,
                            message=failure_message(exc, stage),
                            retry_at=time.time() + min(3600, 5 * 2 ** min(10, failures - 1)),
                        )
                        save_job(path, base)
            return False
        finally:
            with transaction(self.service.paths):
                self._working_sessions.pop(lane, None)
