"""独立于客户端连接执行完整 Dream 的策略。"""

from __future__ import annotations

import time

from ..repo.jobs import job_key, read_job, save_job
from .dream import Dream


class DreamSchedule:
    def __init__(self, service, dream: Dream):
        self.service = service
        self.dream = dream
        self.path = job_key(service.paths, "dream", "schedule")

    def next_at(self) -> float | None:
        return (read_job(self.path) or {}).get("next_at")

    def due(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return (self.next_at() or 0) <= now or self.dream.resume_due(now)

    def reschedule(self, now: float | None = None, *, next_at: float | None = None) -> None:
        """修改自动运行开关、周期或下次开始时间后，立即更新下一次自动执行时间。"""
        config = self.service.config.chat
        now = time.time() if now is None else now
        with self.service.work.write():
            if not config.auto_reflect:
                return
            if next_at is not None:
                target = float(next_at)
            else:
                interval = max(60.0, config.dream_auto_interval_hours * 3600)
                target = now + interval
            save_job(self.path, {"next_at": target})

    def tick(self, now: float | None = None) -> None:
        config = self.service.config.chat
        if not config.auto_reflect:
            return
        now = time.time() if now is None else now
        interval = max(60.0, config.dream_auto_interval_hours * 3600)
        with self.service.work.read():
            saved = read_job(self.path)
            scheduled_due = not saved or saved["next_at"] <= now
            if not scheduled_due and not self.dream.resume_due(now):
                return
            revision = self.service.dream_version()
            if saved and scheduled_due:
                fingerprint = self.dream.current_evidence_fingerprint()
        with self.service.work.write():
            if read_job(self.path) != saved or self.service.dream_version() != revision:
                return
            if not saved:
                save_job(self.path, {"next_at": now + interval})
            elif scheduled_due:
                # 到达新周期时，若上一轮仍未跑完则直接忽略旧任务，按最新证据重开一轮。
                self.dream.request_if_needed(fingerprint, fresh=True)
                save_job(self.path, {"next_at": now + interval})
            elif self.dream.resume_due(now):
                self.dream.request()
