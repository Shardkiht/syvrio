"""Vault 定时与手动快照备份服务。"""

from __future__ import annotations

import errno
from datetime import datetime, time, timedelta
from threading import Lock

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.base.time import parse_timestamp, serialize_timestamp, utc_now

from ...infra.config import Config
from ...infra.observability.diagnostics import record_event
from .models import BackupResult
from .repo.backup import (
    create_snapshot_zip,
    list_snapshots,
    read_backup_state,
    write_backup_state,
)

RETRY_BACKOFF = timedelta(minutes=30)


def failure_text(error: BaseException) -> str:
    """把备份失败归约为脱敏的固定文案；原文只进诊断事件。

    异常原文常带本机绝对路径、文件名甚至凭据片段，不能直接进 health 与界面。
    """
    if isinstance(error, OSError) and error.errno is not None:
        if error.errno == errno.ENOSPC:
            return "Backup failed: the disk is full. Free some space and retry."
        if error.errno in {errno.EACCES, errno.EPERM}:
            return "Backup failed: the backup folder is not writable. Check its permissions."
        if error.errno == errno.EROFS:
            return "Backup failed: the backup folder is read-only."
    name = type(error).__name__.lower()
    text = str(error).lower()
    if "timeout" in name or "timed out" in text:
        return "Backup failed: writing the snapshot timed out. Retry."
    if "locked" in text or "busy" in text:
        return "Backup failed: the database was busy. Retry in a moment."
    return "Backup failed unexpectedly. Check the backup folder and diagnostics, then retry."


def _parse_hhmm(value: str) -> time:
    hour, minute = value.split(":", 1)
    return time(int(hour), int(minute))


def _local_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now().astimezone()
    if now.tzinfo is None:
        return now.astimezone()
    return now.astimezone()


def _next_clock_after(moment: datetime, hhmm: str) -> datetime:
    target_time = _parse_hhmm(hhmm)
    candidate = moment.replace(
        hour=target_time.hour, minute=target_time.minute, second=0, microsecond=0
    )
    if candidate <= moment:
        candidate += timedelta(days=1)
    return candidate


def _next_interval_target(last_success: datetime, interval_days: int, hhmm: str) -> datetime:
    local_last = last_success.astimezone()
    target_time = _parse_hhmm(hhmm)
    target_date = local_last.date() + timedelta(days=max(1, interval_days))
    return datetime.combine(target_date, target_time, tzinfo=local_last.tzinfo)


class BackupService:
    """管理 Vault 主库的定期 .zip 快照备份与状态查询（不含外部附件）。"""

    def __init__(self, config: Config, paths: SyvrioPaths) -> None:
        self.config = config
        self.paths = paths
        self._lock = Lock()
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    def _compute_next_due(self, state: dict, now: datetime) -> datetime | None:
        cfg = self.config.backup
        if not cfg.enabled:
            return None
        last_success_raw = state.get("last_success_at")
        if isinstance(last_success_raw, str) and last_success_raw:
            try:
                last_success = parse_timestamp(last_success_raw)
                return _next_interval_target(last_success, cfg.interval_days, cfg.time)
            except ValueError:
                pass
        first_due_raw = state.get("first_due_at")
        if isinstance(first_due_raw, str) and first_due_raw:
            try:
                return parse_timestamp(first_due_raw).astimezone(now.tzinfo)
            except ValueError:
                pass
        return None

    def ensure_schedule_initialized(self, now: datetime | None = None) -> None:
        """首次启用时登记下一次计划窗口，避免初始化瞬间触发并支持下次启动补偿。"""
        if not self.config.backup.enabled:
            return
        state = read_backup_state(self.paths)
        if state.get("last_success_at") or state.get("first_due_at"):
            return
        local = _local_now(now)
        first_due = _next_clock_after(local, self.config.backup.time)
        state["first_due_at"] = serialize_timestamp(first_due)
        write_backup_state(self.paths, state)

    def due(self, now: datetime | None = None) -> bool:
        cfg = self.config.backup
        if not cfg.enabled or self._running:
            return False
        local = _local_now(now)
        state = read_backup_state(self.paths)
        retry_raw = state.get("retry_after")
        if isinstance(retry_raw, str) and retry_raw:
            try:
                if local < parse_timestamp(retry_raw).astimezone(local.tzinfo):
                    return False
            except ValueError:
                pass
        target = self._compute_next_due(state, local)
        if target is None:
            # 尚未登记首个窗口：锚定到即将到来的 backup.time，本次不立即执行。
            first_due = _next_clock_after(local, cfg.time)
            state["first_due_at"] = serialize_timestamp(first_due)
            write_backup_state(self.paths, state)
            return False
        return local >= target

    def run(self, trigger: str = "manual", *, now: datetime | None = None) -> BackupResult:
        if not self._lock.acquire(blocking=False):
            return BackupResult(
                status="skipped", trigger=trigger, error="A backup is already running."
            )
        self._running = True
        try:
            local = _local_now(now)
            current_utc = utc_now() if now is None else local.astimezone(utc_now().tzinfo)
            created_at = serialize_timestamp(current_utc)
            try:
                filename, size, pruned = create_snapshot_zip(
                    self.paths,
                    keep=self.config.backup.keep,
                    local_now=local,
                    utc_now=current_utc,
                )
            except Exception as exc:  # noqa: BLE001
                record_event("backup.failed", exc)
                state = read_backup_state(self.paths)
                state.update(
                    {
                        "last_run_at": created_at,
                        "last_trigger": trigger,
                        "last_status": "failed",
                        "last_error": failure_text(exc),
                    }
                )
                if trigger == "scheduled":
                    state["retry_after"] = serialize_timestamp(current_utc + RETRY_BACKOFF)
                write_backup_state(self.paths, state)
                return BackupResult(
                    status="failed",
                    trigger=trigger,
                    created_at=created_at,
                    error=failure_text(exc),
                )

            state = read_backup_state(self.paths)
            state.update(
                {
                    "last_success_at": created_at,
                    "last_run_at": created_at,
                    "last_trigger": trigger,
                    "last_status": "ok",
                    "last_error": None,
                    "last_file": filename,
                    "last_size": size,
                }
            )
            state.pop("retry_after", None)
            state.pop("first_due_at", None)
            write_backup_state(self.paths, state)
            return BackupResult(
                status="ok",
                trigger=trigger,
                filename=filename,
                size=size,
                pruned=pruned,
                created_at=created_at,
            )
        finally:
            self._running = False
            self._lock.release()

    def record_failure(self, error: BaseException) -> None:
        """调度器层失败同样落盘失败状态，供 health 与顶栏提示。"""
        with self._lock:
            state = read_backup_state(self.paths)
            now = utc_now()
            state.update(
                {
                    "last_run_at": serialize_timestamp(now),
                    "last_trigger": "scheduled",
                    "last_status": "failed",
                    "last_error": failure_text(error),
                    "retry_after": serialize_timestamp(now + RETRY_BACKOFF),
                }
            )
            write_backup_state(self.paths, state)

    def status(self, *, now: datetime | None = None) -> dict:
        """返回可安全展示给 Web/CLI 的状态快照，不包含本机绝对路径。"""
        cfg = self.config.backup
        local = _local_now(now)
        state = read_backup_state(self.paths)
        snapshots = list_snapshots(self.paths)
        next_due = self._compute_next_due(state, local)
        if next_due is None and cfg.enabled:
            next_due = _next_clock_after(local, cfg.time)
        interval_label = (
            f"Daily at {cfg.time}"
            if cfg.interval_days == 1
            else f"Every {cfg.interval_days} days at {cfg.time}"
        )
        return {
            "enabled": cfg.enabled,
            "schedule": interval_label,
            "interval_days": cfg.interval_days,
            "time": cfg.time,
            "keep": cfg.keep,
            "backup_count": len(snapshots),
            "latest_file": snapshots[0].name if snapshots else state.get("last_file"),
            "last_backup_at": state.get("last_success_at"),
            "next_backup_at": serialize_timestamp(next_due) if next_due is not None else None,
            "last_status": state.get("last_status"),
            "last_error": state.get("last_error"),
            "running": self._running,
        }


class BackupScheduler:
    """复用通用周期调度器定期检查定时备份计划，到期时执行热备。"""

    def __init__(self, backup: BackupService, work, *, interval: float = 30.0) -> None:
        from syvrio.backend.infra.jobs import PeriodicTask

        self._task = PeriodicTask(
            name="syvrio-backup-scheduler",
            due=backup.due,
            run=lambda: backup.run("scheduled"),
            work=work,
            error_event="backup.scheduler_failed",
            interval=interval,
            on_error=backup.record_failure,
        )

    def start(self) -> None:
        self._task.start()

    def stop(self) -> None:
        self._task.stop()
