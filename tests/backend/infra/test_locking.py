from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from syvrio.backend.infra.persistence.locking import VaultLock


def _run_concurrent_first_acquire(lock_path: Path, workers: int = 8) -> int:
    barrier = threading.Barrier(workers)
    acquired = 0
    counter_guard = threading.Lock()

    def worker(_index: int) -> None:
        nonlocal acquired
        lock = VaultLock(lock_path)
        barrier.wait()
        with lock:
            with counter_guard:
                acquired += 1

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(worker, range(workers)))
    return acquired


def test_concurrent_first_acquire_on_new_lock_file_never_raises(tmp_path):
    """多个独立锁对象并发抢占新建空锁文件时，不应在 Windows 上触发首字节写冲突。"""
    for round_index in range(20):
        lock_path = tmp_path / f"fresh-{round_index}.lock"
        assert _run_concurrent_first_acquire(lock_path) == 8
        assert lock_path.exists()
