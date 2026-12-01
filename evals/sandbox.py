"""将合成评测数据与调用者的 Syvrio 文件分开存放。"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from syvrio.backend.domain.model.paths import SyvrioPaths
from syvrio.backend.infra.config import Config, EmbeddingConfig, RetrievalConfig
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.infra.persistence.memory.store import MemoryStore
from syvrio.backend.infra.persistence.paths import bind_runtime
from syvrio.backend.shared.time import parse_timestamp

if __package__:
    from .retrieval_fixture import MODEL
else:
    from retrieval_fixture import MODEL


def local_hybrid_config(vault: Path) -> Config:
    """两种字段检索基准共用同一离线编码器。"""
    return Config(
        vault=vault,
        retrieval=RetrievalConfig(
            method="hybrid",
            embedding=EmbeddingConfig(backend="local", model=MODEL),
        ),
    )


@contextmanager
def eval_environment(root: Path) -> Iterator[Path]:
    """将进程绑定到本次评测的路径，并提供对应的 Vault 目录。"""
    root = root.resolve()
    paths = {
        "SYVRIO_CONFIG": root / "config.toml",
        "SYVRIO_VAULT": root / "vault",
        "SYVRIO_RUNTIME": root / "runtime",
    }
    previous = {key: os.environ.get(key) for key in paths}
    try:
        os.environ.update({key: str(path) for key, path in paths.items()})
        layout = SyvrioPaths(paths["SYVRIO_VAULT"], paths["SYVRIO_RUNTIME"])
        bind_runtime(layout)
        yield paths["SYVRIO_VAULT"]
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def seed_topic(vault, topic, rows, title):
    store = MemoryStore(vault)
    with transaction(store.paths):
        for ident, text in rows:
            store.append(
                topic,
                text,
                entry_id=ident,
                title=title,
                when=parse_timestamp("2024-01-01T00:00:00Z"),
            )
