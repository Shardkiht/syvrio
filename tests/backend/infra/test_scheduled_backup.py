"""定时 .zip 快照备份：配置校验、热备打包、滚动清理、计划补偿、后台调度与快照还原。"""

from __future__ import annotations

import json
import sqlite3
import time
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest

from syvrio.backend.infra.config import BackupConfig, Config, ConfigError, load_config
from syvrio.backend.infra.persistence.attachments import AttachmentBatch
from syvrio.backend.infra.persistence.backup import assemble
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.modules.jobs import BackupScheduler
from syvrio.backend.modules.memory import MemoryService
from syvrio.backend.modules.sessions.repo.store import SessionStore
from syvrio.backend.modules.vault import BackupService, open_vault, save_soul_document
from syvrio.backend.modules.vault.repo.backup import list_snapshots, write_backup_state
from syvrio.backend.shared.paths import SyvrioPaths
from syvrio.backend.shared.time import serialize_timestamp

pytestmark = pytest.mark.memory


def test_backup_config_defaults_and_validation(tmp_path):
    path = tmp_path / "config.toml"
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


def test_ensure_backup_state_table_upgrades_legacy_database(tmp_path):
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime")
    with transaction(paths) as db:
        db.execute("DROP TABLE backup_state")
    with transaction(paths, write=False) as db:
        assert (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='backup_state'"
            ).fetchone()
            is not None
        )


def test_snapshot_zip_contains_db_and_soul_excludes_attachments_and_restores(tmp_path):
    config = Config(vault=tmp_path / "vault", backup=BackupConfig(keep=4))
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    entry = service.note("定时快照里必须保留这条记忆", topic="notes")
    save_soul_document(service.paths, "你是定时备份测试人设。")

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

    archive = service.paths.vault_dir / "backups" / result.filename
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


def test_restore_rejects_tampered_or_invalid_snapshot_zip(tmp_path):
    config = Config(vault=tmp_path / "vault")
    service = MemoryService(config)
    open_vault(service.paths, service.initialize_files)
    backup = BackupService(config, service.paths)
    result = backup.run("manual")
    original = service.paths.vault_dir / "backups" / result.filename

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
        "syvrio.backend.modules.vault.backup.create_snapshot_zip",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )

    failed = backup.run("scheduled", now=now)
    assert failed.status == "failed" and "disk full" in (failed.error or "")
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
