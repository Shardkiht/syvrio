"""定时 .zip 快照备份：配置校验、热备打包、滚动清理、计划补偿、后台调度与快照还原。"""

from __future__ import annotations

import errno
import json
import sqlite3
import time
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.base.time import serialize_timestamp
from syvrio.backend.infra.config import BackupConfig, Config, ConfigError, load_config
from syvrio.backend.infra.persistence.attachments import AttachmentBatch
from syvrio.backend.infra.persistence.backup import assemble
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.modules.memory import MemoryService, save_soul_document
from syvrio.backend.modules.sessions.repo.store import SessionStore
from syvrio.backend.modules.system import BackupScheduler, BackupService, open_vault
from syvrio.backend.modules.system.repo.backup import list_snapshots, write_backup_state

pytestmark = pytest.mark.memory


def test_backup_config_defaults_and_validation(tmp_path):
    path = tmp_path / "service.toml"
    path.write_text("", encoding="utf-8")
    loaded = load_config(path)
    assert loaded.backup == BackupConfig(enabled=True, interval_days=7, time="04:00", keep=4)

    path.write_text(
        '[backup]\nenabled = false\ninterval_days = 3\ntime = "02:30"\nkeep = 6\n',
        encoding="utf-8",
    )
    custom = load_config(path)
    assert custom.backup == BackupConfig(enabled=False, interval_days=3, time="02:30", keep=6)

    for invalid, match in (
        ('[backup]\ntime = "25:00"\n', "HH:MM"),
        ('[backup]\ntime = "4:00"\n', "HH:MM"),
        ("[backup]\ninterval_days = 0\n", "必须大于 0"),
        ("[backup]\nkeep = 0\n", "必须大于 0"),
        ('[backup]\nenabled = "yes"\n', "必须是布尔值"),
    ):
        path.write_text(invalid, encoding="utf-8")
        with pytest.raises(ConfigError, match=match):
            load_config(path)


def test_snapshot_zip_contains_db_and_soul_excludes_attachments_and_restores(tmp_path):
    config = Config(vault=tmp_path / "vault", backup=BackupConfig(keep=4))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    from syvrio.backend.infra.persistence.settings import read_setting, write_setting

    entry = service.note("定时快照里必须保留这条记忆", topic="notes")
    save_soul_document(service.paths, "你是定时备份测试人设。")
    write_setting(service.paths, "llm", {"provider": "deepseek", "model": "backup-check"})

    sessions = SessionStore(service.paths)
    session = sessions.create()
    sessions.rename(session, "带附件的会话")
    batch = AttachmentBatch.stage(
        sessions.attachments_dir, [("sample.txt", BytesIO(b"excluded attachment bytes"))]
    )
    with batch.sending(sessions.paths):
        item = batch.files[0]
        sessions.append(
            session,
            {
                "type": "message",
                "role": "user",
                "content": "看看这个附件",
                "id": "m-attach",
                "attachments": [
                    {
                        "id": item.id,
                        "sha256": item.sha256,
                        "size": item.size,
                        "name": item.name,
                        "media_type": item.media_type,
                    }
                ],
            },
        )

    backup = BackupService(config, service.paths)
    result = backup.run("manual")
    assert result.status == "ok"
    assert (
        result.filename
        and result.filename.startswith("syvrio-")
        and result.filename.endswith(".zip")
    )
    assert result.size > 0 and result.pruned == 0

    archive = service.paths.vault_dir.parent / "backups" / result.filename
    assert archive.is_file()
    with zipfile.ZipFile(archive, "r") as zf:
        assert set(zf.namelist()) == {"syvrio.sqlite3", "manifest.json"}
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["version"] == 1
        assert manifest["kind"] == "snapshot"
        assert set(manifest["files"]) == {"syvrio.sqlite3"}
        assert manifest["size"] > 0

    # 从 .zip 快照还原到全新目录：记忆、会话、Soul 完整恢复，不要求外部附件文件存在。
    restored = assemble(archive, tmp_path / "restored-vault", restore=True)
    recovered = SyvrioPaths(restored, tmp_path / "restored-runtime")
    with transaction(recovered, write=False) as db:
        assert (
            db.execute("SELECT text FROM memories WHERE id=?", (entry.id,)).fetchone()[0]
            == entry.text
        )
        assert (
            db.execute("SELECT body FROM soul WHERE singleton=1").fetchone()[0]
            == "你是定时备份测试人设。"
        )
        assert (
            db.execute("SELECT title FROM sessions WHERE id=?", (session.id,)).fetchone()[0]
            == "带附件的会话"
        )
        assert db.execute("SELECT count(*) FROM backup_state").fetchone()[0] == 0
    assert read_setting(recovered, "llm") == {"provider": "deepseek", "model": "backup-check"}


def test_restore_rejects_tampered_or_invalid_snapshot_zip(tmp_path):
    config = Config(vault=tmp_path / "vault")
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)
    result = backup.run("manual")
    original = service.paths.vault_dir.parent / "backups" / result.filename

    # 1. 篡改数据库字节导致 SHA-256 不匹配
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(original, "r") as src, zipfile.ZipFile(tampered, "w") as dst:
        dst.writestr("manifest.json", src.read("manifest.json"))
        dst.writestr("syvrio.sqlite3", src.read("syvrio.sqlite3") + b"junk")
    with pytest.raises(ValueError, match="checksum mismatch"):
        assemble(tampered, tmp_path / "out-tampered", restore=True)
    assert not (tmp_path / "out-tampered").exists()

    # 2. 注入多余成员（含路径穿越）
    extra = tmp_path / "extra.zip"
    with zipfile.ZipFile(original, "r") as src, zipfile.ZipFile(extra, "w") as dst:
        for name in src.namelist():
            dst.writestr(name, src.read(name))
        dst.writestr("../escape.txt", b"nope")
    with pytest.raises(ValueError, match="Invalid snapshot archive members"):
        assemble(extra, tmp_path / "out-extra", restore=True)
    assert not (tmp_path / "out-extra").exists()


def test_rolling_retention_prunes_oldest_snapshots(tmp_path):
    config = Config(vault=tmp_path / "vault", backup=BackupConfig(keep=2))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)

    base = datetime(2026, 12, 1, 4, 0, 0, tzinfo=timezone.utc)
    names = []
    for day in range(4):
        res = backup.run("scheduled", now=base + timedelta(days=day * 7))
        assert res.status == "ok"
        names.append(res.filename)
        if day >= 2:
            assert res.pruned == 1

    remaining = [p.name for p in list_snapshots(service.paths)]
    assert remaining == [names[3], names[2]]


def test_schedule_due_weekly_interval_and_startup_catchup(tmp_path):
    config = Config(vault=tmp_path / "vault", backup=BackupConfig(interval_days=7, time="04:00"))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)

    tz = datetime.now().astimezone().tzinfo
    day1_morning = datetime(2026, 12, 1, 9, 0, 0, tzinfo=tz)
    # 首次检查登记次日 04:00，不立即触发。
    assert backup.due(day1_morning) is False
    # 次日 03:59 尚未到期。
    assert backup.due(datetime(2026, 12, 2, 3, 59, 0, tzinfo=tz)) is False
    # 关机错过 04:00，次日 09:00 开机立即补偿到期。
    day2_morning = datetime(2026, 12, 2, 9, 0, 0, tzinfo=tz)
    assert backup.due(day2_morning) is True

    res = backup.run("scheduled", now=day2_morning)
    assert res.status == "ok"
    # 成功后按 interval_days=7 计算下一次窗口：2026-12-09 04:00。
    assert backup.due(datetime(2026, 12, 8, 23, 59, 0, tzinfo=tz)) is False
    assert backup.due(datetime(2026, 12, 9, 3, 59, 0, tzinfo=tz)) is False
    assert backup.due(datetime(2026, 12, 9, 4, 0, 0, tzinfo=tz)) is True

    # 关闭开关后永不到期。
    config.backup.enabled = False
    assert backup.due(datetime(2026, 12, 20, 4, 0, 0, tzinfo=tz)) is False


def test_scheduler_runs_overdue_backup_in_background(tmp_path):
    config = Config(vault=tmp_path / "vault", backup=BackupConfig(interval_days=7, time="04:00"))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)

    past = datetime.now().astimezone() - timedelta(hours=2)
    write_backup_state(service.paths, {"first_due_at": serialize_timestamp(past)})

    @contextmanager
    def work():
        yield True

    scheduler = BackupScheduler(backup, work, interval=0.05)
    scheduler.start()
    try:
        deadline = time.monotonic() + 10
        while backup.status()["last_status"] != "ok" and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(list_snapshots(service.paths)) == 1
        status = backup.status()
        assert status["last_status"] == "ok"
        assert status["backup_count"] == 1
        assert status["last_backup_at"] is not None
    finally:
        scheduler.stop()


def test_scheduled_failure_applies_retry_backoff(tmp_path, monkeypatch):
    config = Config(vault=tmp_path / "vault", backup=BackupConfig(interval_days=7, time="04:00"))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)

    tz = datetime.now().astimezone().tzinfo
    now = datetime(2026, 12, 10, 4, 0, 0, tzinfo=tz)
    write_backup_state(
        service.paths, {"first_due_at": serialize_timestamp(now - timedelta(minutes=5))}
    )
    monkeypatch.setattr(
        "syvrio.backend.modules.system.backup.create_snapshot_zip",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            OSError(errno.ENOSPC, "No space left on device", "/home/user/vault/backups")
        ),
    )

    failed = backup.run("scheduled", now=now)
    # 对外只给脱敏固定文案：原文里的本机路径不得进结果与 health。
    assert failed.status == "failed"
    assert failed.error == "Backup failed: the disk is full. Free some space and retry."
    assert "No space left" not in (failed.error or "")
    assert "/home/user/vault" not in (failed.error or "")
    # 失败后 30 分钟内退避，避免定时线程空转刷屏。
    assert backup.due(now + timedelta(minutes=10)) is False
    assert backup.due(now + timedelta(minutes=31)) is True
    assert backup.status()["last_status"] == "failed"
    assert (
        sqlite3.connect(service.paths.vault_dir / "syvrio.sqlite3")
        .execute("PRAGMA integrity_check")
        .fetchone()[0]
        == "ok"
    )


def test_sibling_vaults_isolate_backup_status_and_pruning(tmp_path):
    cfg_a = Config(vault=tmp_path / "vault", backup=BackupConfig(keep=1))
    cfg_b = Config(vault=tmp_path / "vault-v2", backup=BackupConfig(keep=1))
    svc_a = MemoryService(cfg_a)
    svc_b = MemoryService(cfg_b)
    open_vault(svc_a.paths, svc_a.initialize_files)
    open_vault(svc_b.paths, svc_b.initialize_files)
    bk_a = BackupService(cfg_a, svc_a.paths)
    bk_b = BackupService(cfg_b, svc_b.paths)

    tz = datetime.now().astimezone().tzinfo
    t1 = datetime(2026, 12, 10, 4, 0, 0, tzinfo=tz)
    t2 = datetime(2026, 12, 11, 4, 0, 0, tzinfo=tz)
    res_b = bk_b.run("manual", now=t1)
    assert res_b.status == "ok"
    assert len(list_snapshots(svc_b.paths)) == 1
    assert len(list_snapshots(svc_a.paths)) == 0

    # Vault A 连续备份并按 keep=1 清理，绝不能删掉同父目录下 Vault B 的快照。
    assert bk_a.run("manual", now=t1).status == "ok"
    assert bk_a.run("manual", now=t2).status == "ok"
    assert bk_a.status()["backup_count"] == 1
    assert bk_b.status()["backup_count"] == 1
    assert len(list_snapshots(svc_b.paths)) == 1
    assert list_snapshots(svc_b.paths)[0].parent == tmp_path / "backups" / "vault-v2"
    assert list_snapshots(svc_a.paths)[0].parent == tmp_path / "backups"
    # 跨 Vault 快照还原仍完全允许。
    restored = assemble(list_snapshots(svc_b.paths)[0], tmp_path / "restored-from-b", restore=True)
    assert (restored / "syvrio.sqlite3").is_file()


def test_scheduler_exception_hook_records_backup_failure(tmp_path):
    config = Config(vault=tmp_path / "vault", backup=BackupConfig(interval_days=7, time="04:00"))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)
    backup.record_failure(RuntimeError("scheduler crashed at /home/user/vault/secret.db"))
    status = backup.status()
    assert status["last_status"] == "failed"
    # 对外只给脱敏固定文案：原文里的本机路径与凭据片段不得进 health。
    assert status["last_error"] == (
        "Backup failed unexpectedly. Check the backup folder and diagnostics, then retry."
    )
    assert "scheduler crashed" not in status["last_error"]
    assert "/home/user/vault" not in status["last_error"]


def test_backup_failure_text_maps_known_causes_without_leaking_raw_error():
    from syvrio.backend.modules.system.backup import failure_text

    disk_full = OSError(errno.ENOSPC, "No space left on device", "/home/user/vault/backups")
    assert failure_text(disk_full) == (
        "Backup failed: the disk is full. Free some space and retry."
    )
    denied = OSError(errno.EACCES, "Permission denied", "/home/user/vault/backups")
    assert failure_text(denied) == (
        "Backup failed: the backup folder is not writable. Check its permissions."
    )
    read_only = OSError(errno.EROFS, "Read-only file system", "/home/user/vault/backups")
    assert failure_text(read_only) == "Backup failed: the backup folder is read-only."
    assert failure_text(TimeoutError("write timed out after 30s")) == (
        "Backup failed: writing the snapshot timed out. Retry."
    )
    assert failure_text(RuntimeError("database is locked")) == (
        "Backup failed: the database was busy. Retry in a moment."
    )
    assert failure_text(sqlite3.OperationalError("database or disk is full")) == (
        "Backup failed: the disk is full. Free some space and retry."
    )
    assert failure_text(sqlite3.OperationalError("attempt to write a readonly database")) == (
        "Backup failed: the backup folder is read-only."
    )
    if hasattr(errno, "EDQUOT"):
        assert failure_text(OSError(errno.EDQUOT, "Disk quota exceeded")) == (
            "Backup failed: the disk is full. Free some space and retry."
        )
    for error in (disk_full, denied, read_only):
        assert "/home/user/vault" not in failure_text(error)


def test_backup_in_memory_fallback_and_legacy_last_error_sanitization(tmp_path, monkeypatch):
    from syvrio.backend.modules.system import backup as backup_module
    from syvrio.backend.modules.system.repo.backup import write_backup_state

    config = Config(vault=tmp_path / "vault", backup=BackupConfig(interval_days=1, time="04:00"))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)

    # 旧库中遗留的非白名单原始错误文案，在 status() 返回前统一替换为通用脱敏文案。
    write_backup_state(
        service.paths,
        {"last_status": "failed", "last_error": "OSError: /home/private/vault/syvrio.sqlite3"},
    )
    sanitized = backup.status()
    assert sanitized["last_error"] == (
        "Backup failed unexpectedly. Check the backup folder and diagnostics, then retry."
    )
    assert "/home/private" not in sanitized["last_error"]

    # 满盘导致快照和状态写库同时失败时，内存兜底仍保留失败态与退避窗口。
    tz = datetime.now().astimezone().tzinfo
    now = datetime(2026, 12, 12, 4, 0, 0, tzinfo=tz)
    write_backup_state(
        service.paths,
        {"first_due_at": datetime(2026, 12, 12, 4, 0, 0, tzinfo=tz).isoformat()},
    )
    monkeypatch.setattr(
        backup_module,
        "create_snapshot_zip",
        lambda *a, **k: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left")),
    )
    monkeypatch.setattr(backup_module, "write_backup_state", lambda *a, **k: False)
    failed = backup.run("scheduled", now=now)
    assert failed.status == "failed"
    assert backup.status()["last_status"] == "failed"
    assert backup.status()["last_error"] == (
        "Backup failed: the disk is full. Free some space and retry."
    )
    assert backup.due(now + timedelta(minutes=10)) is False
    assert backup.due(now + timedelta(minutes=31)) is True


def test_same_second_snapshots_keep_newest_by_numeric_counter(tmp_path):
    config = Config(vault=tmp_path / "vault", backup=BackupConfig(keep=1))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)
    now = datetime(2026, 12, 10, 4, 0, 0, tzinfo=timezone.utc)
    first = backup.run("manual", now=now)
    second = backup.run("manual", now=now)
    third = backup.run("manual", now=now)
    stem = first.filename.removesuffix(".zip")
    assert stem.startswith("syvrio-20261210-")
    assert second.filename == f"{stem}-1.zip"
    assert third.filename == f"{stem}-2.zip"
    assert [p.name for p in list_snapshots(service.paths)] == [third.filename]


def test_due_first_window_survives_state_write_failure(tmp_path, monkeypatch):
    from syvrio.backend.modules.system import backup as backup_module

    config = Config(vault=tmp_path / "vault", backup=BackupConfig(interval_days=7, time="04:00"))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)
    monkeypatch.setattr(backup_module, "write_backup_state", lambda *a, **k: False)
    tz = datetime.now().astimezone().tzinfo
    assert backup.due(datetime(2026, 12, 10, 3, 0, 0, tzinfo=tz)) is False
    # 写库失败后内存兜底保留 first_due_at，下一次检查不会滚动到次日。
    assert backup.due(datetime(2026, 12, 10, 4, 1, 0, tzinfo=tz)) is True


def test_manual_failure_keeps_existing_retry_after_in_memory_fallback(tmp_path, monkeypatch):
    from syvrio.backend.modules.system import backup as backup_module

    config = Config(vault=tmp_path / "vault", backup=BackupConfig(interval_days=7, time="04:00"))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)
    tz = datetime.now().astimezone().tzinfo
    now = datetime(2026, 12, 10, 4, 0, 0, tzinfo=tz)
    retry_after = serialize_timestamp(now + timedelta(minutes=30))
    backup._fallback_state = {"retry_after": retry_after}
    monkeypatch.setattr(
        backup_module,
        "create_snapshot_zip",
        lambda *a, **k: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left")),
    )
    monkeypatch.setattr(backup_module, "write_backup_state", lambda *a, **k: False)
    failed = backup.run("manual", now=now)
    assert failed.status == "failed"
    assert backup._fallback_state["retry_after"] == retry_after
    assert backup.due(now + timedelta(minutes=10)) is False


def test_successful_backup_keeps_state_in_memory_when_write_fails(tmp_path, monkeypatch):
    from syvrio.backend.modules.system import backup as backup_module

    config = Config(vault=tmp_path / "vault", backup=BackupConfig(interval_days=1, time="04:00"))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)
    tz = datetime.now().astimezone().tzinfo
    old = datetime(2026, 12, 1, 4, 0, 0, tzinfo=tz)
    write_backup_state(
        service.paths,
        {
            "last_success_at": serialize_timestamp(old),
            "last_run_at": serialize_timestamp(old),
        },
    )
    monkeypatch.setattr(backup_module, "write_backup_state", lambda *a, **k: False)
    now = datetime(2026, 12, 10, 4, 0, 0, tzinfo=tz)
    result = backup.run("manual", now=now)
    assert result.status == "ok"
    assert backup.status()["last_backup_at"] == result.created_at
    # 成功状态保留在内存兜底，不会因读到旧成功时间而每 30 秒重复备份。
    assert backup.due(now + timedelta(minutes=1)) is False
