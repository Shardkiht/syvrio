from __future__ import annotations

import hashlib
import importlib.util
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from threading import Event, Lock

import numpy as np

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.llm import GenerationCancelled
from syvrio.backend.infra.observability.diagnostics import record_event, record_once
from syvrio.backend.infra.persistence.cache_database import cache_transaction
from syvrio.backend.infra.persistence.database import DatabaseError, after_commit
from syvrio.backend.modules.memory.models import SearchHit
from syvrio.backend.modules.memory.protocols import (
    Embedder,
    RecordSnapshot,
    RecordSource,
    SearchRecord,
)

MIN_SCORE = 0.05
RETRY_COOLDOWN_SECONDS = 60.0


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _unit(matrix: np.ndarray) -> np.ndarray:
    """L2 归一化；零向量兜底，归一化后点积即余弦。"""
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.maximum(norms, 1e-12)


class LocalEmbedder:
    """fastembed 本地推理；模型懒加载，未安装 extra 时 available() 为 False。"""

    def __init__(self, model: str, *, query_prefix: str = ""):
        self.model_id = model
        self.query_prefix = query_prefix
        self._model = None
        self._load_lock = Lock()

    @staticmethod
    def available() -> bool:
        return importlib.util.find_spec("fastembed") is not None

    def _load(self):
        with self._load_lock:
            if self._model is None:
                from fastembed import TextEmbedding

                self._model = TextEmbedding(model_name=self.model_id)
            return self._model

    def embed(self, texts) -> list[list[float]]:
        return [vector.tolist() for vector in self._load().embed(list(texts))]

    def embed_query(self, text: str) -> list[float]:
        query = (
            f"{self.query_prefix}{text}"
            if self.query_prefix and not text.startswith(self.query_prefix)
            else text
        )
        return next(iter(self._load().query_embed([query]))).tolist()


@dataclass(frozen=True, slots=True)
class _VectorIndex:
    revision: int | None
    entries: list[SearchRecord]
    digests: tuple[str, ...]
    matrix: np.ndarray | None


_PROGRAMMING_ERRORS = (TypeError, AttributeError, NameError, AssertionError, IndexError, KeyError)


@dataclass(slots=True)
class _BuildState:
    event: Event
    result: tuple | None = None
    error: BaseException | None = None
    cancelled: bool = False


@dataclass(slots=True)
class _BuildPlan:
    snapshot: RecordSnapshot
    cached: np.ndarray | None
    cache_available: bool
    removed: set[str]
    row_by_digest: dict[str, int]
    kept: list[tuple[SearchRecord, str]]
    kept_rows: list[int]
    fresh: list[tuple[SearchRecord, str]]
    missing: list[tuple[str, str]]
    extra_vectors: dict[str, np.ndarray]
    uses_cached: bool
    dimensions: int | None
    expected_dim: int | None


def _top_rows(scores: np.ndarray, limit: int) -> np.ndarray:
    count = scores.size
    if limit <= 0 or count == 0:
        return np.empty(0, dtype=np.intp)
    if limit >= count or count <= 64:
        return np.argsort(-scores, kind="stable")[:limit]
    candidates = np.argpartition(-scores, limit - 1)[:limit]
    return candidates[np.argsort(-scores[candidates], kind="stable")]


class VectorRetriever:
    """基于一致事实快照的余弦检索。"""

    def __init__(
        self,
        store: RecordSource[SearchRecord],
        embedder: Embedder,
        batch_size: int = 32,
        *,
        paths: SyvrioPaths | None = None,
        current_revision: Callable[[], int | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.store = store
        self.paths = paths
        self._current_revision = current_revision or (lambda: store.snapshot().revision)
        self.embedder = embedder
        self._cache_id = getattr(embedder, "cache_id", embedder.model_id)
        self.batch_size = batch_size
        self._index = _VectorIndex(-1, [], (), None)
        self._cache_available = True
        self._digest_cache: dict[str, tuple[str, str]] = {}
        self._degraded = False
        self._clock = clock
        self._retry_at = 0.0
        self._index_lock = Lock()
        self._builds: dict[tuple[int | None, int | None], _BuildState] = {}

    @property
    def degraded(self) -> bool:
        """向量后端是否降级；冷却到期后的成功重试会清除此状态。"""
        return self._degraded

    def _mark_degraded(self, error: BaseException | None = None) -> None:
        self._degraded = True
        self._retry_at = self._clock() + RETRY_COOLDOWN_SECONDS
        if error is not None:
            record_once("retrieval.vector_degraded", error)

    def sync(self, *, expected_dim: int | None = None) -> None:
        """与记忆条目对齐：复用未变更向量，只为新增/变更条目计算 embedding。"""
        snapshot = self.store.snapshot()
        self._index_for(snapshot, expected_dim=expected_dim, refresh=True)

    @staticmethod
    def _check_cancel(cancel: Event | None) -> None:
        if cancel is not None and cancel.is_set():
            raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)

    def _index_for(
        self,
        snapshot: RecordSnapshot,
        *,
        expected_dim: int | None = None,
        refresh: bool = False,
        cancel: Event | None = None,
    ) -> _VectorIndex | None:
        key = (snapshot.revision, expected_dim)
        while True:
            self._check_cancel(cancel)
            with self._index_lock:
                if self._degraded and self._clock() < self._retry_at:
                    return None
                index = self._index
                if (
                    not refresh
                    and not self._degraded
                    and index.revision == snapshot.revision
                    and (
                        expected_dim is None
                        or index.matrix is not None
                        and index.matrix.shape[1] == expected_dim
                    )
                ):
                    return index
                state = self._builds.get(key)
                if state is not None:
                    # 已有可用旧索引时先服务 recall，等待重建完成再发布新索引。
                    if index.revision >= 0 and (
                        expected_dim is None
                        or (index.matrix is not None and index.matrix.shape[1] == expected_dim)
                    ):
                        return index
                    owner = False
                else:
                    state = _BuildState(Event())
                    self._builds[key] = state
                    owner = True
            if not owner:
                while not state.event.wait(0.05):
                    self._check_cancel(cancel)
                if state.cancelled:
                    # 原构建者被用户取消时，未取消的等待者重入循环接管构建，不静默返回空结果。
                    self._check_cancel(cancel)
                    continue
                if state.error is not None:
                    raise state.error
                return None if state.result is None else state.result[0]
            break

        try:
            built = self._build(
                snapshot, expected_dim=expected_dim, digest_for=cache(text_hash), cancel=cancel
            )
            if built is None:
                with self._index_lock:
                    state.result = None
                    if self._builds.get(key) is state:
                        del self._builds[key]
                    state.event.set()
                return None
            index, fresh, removed = built
            with self._index_lock:
                self._degraded = False
                if index.revision is None or index.revision < self._index.revision:
                    result_index = index
                else:
                    self._index = index
                    if len(self._digest_cache) > len(index.entries):
                        active_ids = {entry.id for entry in index.entries}
                        for stale_id in list(self._digest_cache.keys() - active_ids):
                            del self._digest_cache[stale_id]
                    result_index = index
                state.result = (result_index, fresh, removed)
                if self._builds.get(key) is state:
                    del self._builds[key]
                state.event.set()

            # 提交后才发布衍生数据，且不在等待磁盘时持有内存索引锁。
            if self.paths is not None and (fresh or removed):

                def persist():
                    matrix = result_index.matrix[-len(fresh) :] if fresh else None
                    try:
                        self._save_cache(fresh, matrix, removed, result_index.revision)
                    except (sqlite3.Error, OSError, DatabaseError) as exc:
                        # 结果已在内存中可用，业务提交后失败的缓存写入仅影响下次复用。
                        record_once("degraded.vector_cache", exc)

                after_commit(persist)
            return result_index
        except GenerationCancelled:
            with self._index_lock:
                state.cancelled = True
                state.result = None
                if self._builds.get(key) is state:
                    del self._builds[key]
                state.event.set()
            raise
        except BaseException as exc:
            with self._index_lock:
                state.error = exc
                if self._builds.get(key) is state:
                    del self._builds[key]
                state.event.set()
            raise

    def _prepare_build(
        self,
        snapshot: RecordSnapshot,
        *,
        expected_dim: int | None,
        digest_for: Callable[[str], str],
    ) -> _BuildPlan | None:
        with self._index_lock:
            if self._degraded and self._clock() < self._retry_at:
                return None
            entries = snapshot.records
            # 同 ID 条目只保留首个：历史数据若存在重复 ID，去重避免矩阵行错位。
            unique: dict[str, SearchRecord] = {}
            for entry in entries:
                unique.setdefault(entry.id, entry)
            entries = list(unique.values())

            # 冷启动读一次 SQLite 全表预热内存；已有已提交内存索引时直接复用，避免每次写入全表读盘。
            warm_memory = self._index.revision >= 0
            if not warm_memory and self._cache_available:
                try:
                    ids, hashes, cached = self._load_cache()
                except (sqlite3.Error, OSError, DatabaseError) as exc:
                    # 磁盘缓存不可用时按输入摘要复用上次成功的内存向量。不覆盖未知文件。
                    record_once("degraded.vector_cache", exc)
                    self._cache_available = False
                    cached = self._index.matrix
                    ids = [entry.id for entry in self._index.entries]
                    hashes = list(self._index.digests)
            else:
                cached = self._index.matrix
                ids = [entry.id for entry in self._index.entries]
                hashes = list(self._index.digests)

            cache_available = self._cache_available
            removed = set(ids).difference(unique)
            if expected_dim is not None and cached is not None and cached.shape[1] != expected_dim:
                cached = None
            current = dict(zip(ids, hashes, strict=True)) if cached is not None else {}
            row_by_digest: dict[str, int] = {}
            if cached is not None:
                for row_idx, digest in enumerate(hashes):
                    row_by_digest[digest] = row_idx

            kept: list[tuple[SearchRecord, str]] = []
            kept_rows: list[int] = []
            fresh: list[tuple[SearchRecord, str]] = []
            missing: dict[str, str] = {}
            for entry in entries:
                cached_digest = self._digest_cache.get(entry.id)
                if cached_digest is not None and cached_digest[0] == entry.embedding_text:
                    digest = cached_digest[1]
                else:
                    digest = digest_for(entry.embedding_text)
                    self._digest_cache[entry.id] = (entry.embedding_text, digest)
                if current.get(entry.id) == digest and digest in row_by_digest:
                    kept.append((entry, digest))
                    kept_rows.append(row_by_digest[digest])
                else:
                    fresh.append((entry, digest))
                    if digest not in row_by_digest:
                        missing.setdefault(digest, entry.embedding_text)

            # 热态增量时若存在变更条目，按主键定点查 SQLite 以复用其他进程已算好的向量。
            extra_vectors: dict[str, np.ndarray] = {}
            if missing and warm_memory and cache_available and self.paths is not None:
                missing_ids = [entry.id for entry, digest in fresh if digest in missing]
                target_dim = (
                    expected_dim
                    if expected_dim is not None
                    else (
                        cached.shape[1]
                        if cached is not None
                        and (kept_rows or any(d in row_by_digest for _, d in fresh))
                        else None
                    )
                )
                try:
                    loaded = self._load_cache_rows(missing_ids, expected_dim=target_dim)
                except (sqlite3.Error, OSError, DatabaseError) as exc:
                    record_once("degraded.vector_cache", exc)
                    self._cache_available = False
                    cache_available = False
                else:
                    for digest, vec in loaded.items():
                        if digest in missing:
                            extra_vectors[digest] = vec
                            del missing[digest]

            # 相同输入可以共用一次嵌入，每个事实仍保留自己的 ID 和检索结果。
            uses_cached = bool(kept_rows) or any(
                digest in row_by_digest or digest in extra_vectors for _, digest in fresh
            )
            if cached is not None and (kept_rows or any(d in row_by_digest for _, d in fresh)):
                dimensions: int | None = cached.shape[1]
            elif extra_vectors:
                dimensions = next(iter(extra_vectors.values())).size
            else:
                dimensions = None
            return _BuildPlan(
                snapshot=snapshot,
                cached=cached,
                cache_available=cache_available,
                removed=removed,
                row_by_digest=row_by_digest,
                kept=kept,
                kept_rows=kept_rows,
                fresh=fresh,
                missing=list(missing.items()),
                extra_vectors=extra_vectors,
                uses_cached=uses_cached,
                dimensions=dimensions,
                expected_dim=expected_dim,
            )

    def _build(
        self,
        snapshot: RecordSnapshot,
        *,
        expected_dim: int | None,
        digest_for: Callable[[str], str],
        cancel: Event | None = None,
    ):
        plan = self._prepare_build(snapshot, expected_dim=expected_dim, digest_for=digest_for)
        if plan is None:
            return None
        # 远程 embedding 在索引锁外执行，避免重建期间阻塞其他 recall。
        for start in range(0, len(plan.missing), self.batch_size):
            self._check_cancel(cancel)
            batch = plan.missing[start : start + self.batch_size]
            try:
                values = np.array(
                    self.embedder.embed([text for _, text in batch]), dtype=np.float32
                )
                if values.ndim != 2 or values.shape[0] != len(batch):
                    raise ValueError(ErrorMessage.EMBEDDING_SHAPE_OR_COUNT_DOES_NOT_MATCH_THE_INPUT)
                if values.shape[1] == 0 or not np.isfinite(values).all():
                    raise ValueError(
                        ErrorMessage.EMBEDDING_CONTAINS_NO_DIMENSIONS_OR_HAS_NON_FINITE_VALUES
                    )
                if plan.expected_dim is not None and values.shape[1] != plan.expected_dim:
                    mismatch = ValueError(
                        ErrorMessage.EMBEDDING_DIMENSIONS_DO_NOT_MATCH_THE_EXPECTED_OR_EXISTING_VECTORS
                    )
                    record_event("retrieval.vector_dimension_failed", mismatch)
                    with self._index_lock:
                        self._mark_degraded(mismatch)
                    return None
                if plan.dimensions is not None and plan.dimensions != values.shape[1]:
                    if plan.uses_cached and plan.expected_dim is None:
                        return self._build(
                            snapshot,
                            expected_dim=values.shape[1],
                            digest_for=digest_for,
                            cancel=cancel,
                        )
                    raise ValueError(
                        ErrorMessage.EMBEDDING_DIMENSIONS_DO_NOT_MATCH_THE_EXPECTED_OR_EXISTING_VECTORS
                    )
                plan.dimensions = values.shape[1]
                plan.extra_vectors.update(
                    zip((digest for digest, _ in batch), _unit(values), strict=True)
                )
                self._check_cancel(cancel)
            except GenerationCancelled:
                raise
            except Exception as exc:
                if isinstance(exc, _PROGRAMMING_ERRORS):
                    raise
                # 冷却内停用整条向量路；不覆盖成功缓存，恢复后仍可增量复用。
                with self._index_lock:
                    self._mark_degraded(exc)
                return None
        try:
            return self._assemble(plan)
        except GenerationCancelled:
            raise
        except Exception as exc:
            if isinstance(exc, _PROGRAMMING_ERRORS):
                raise
            with self._index_lock:
                self._mark_degraded(exc)
            return None

    def _assemble(self, plan: _BuildPlan):
        ordered = plan.kept + plan.fresh
        cached = plan.cached
        fresh = plan.fresh
        kept_rows = plan.kept_rows
        if not ordered:
            matrix = None
        elif not fresh and cached is not None:
            if len(kept_rows) == cached.shape[0] and kept_rows == list(range(len(kept_rows))):
                matrix = cached
            else:
                matrix = cached[kept_rows]
        elif not kept_rows:
            matrix = np.stack(
                [
                    cached[plan.row_by_digest[digest]]
                    if cached is not None and digest in plan.row_by_digest
                    else plan.extra_vectors[digest]
                    for _, digest in fresh
                ]
            )
        else:
            assert cached is not None
            n_kept = len(kept_rows)
            matrix = np.empty((n_kept + len(fresh), cached.shape[1]), dtype=cached.dtype)
            if n_kept == cached.shape[0] and kept_rows == list(range(n_kept)):
                matrix[:n_kept] = cached
            else:
                np.take(cached, kept_rows, axis=0, out=matrix[:n_kept])
            for offset, (_, digest) in enumerate(fresh):
                matrix[n_kept + offset] = (
                    cached[plan.row_by_digest[digest]]
                    if digest in plan.row_by_digest
                    else plan.extra_vectors[digest]
                )
        index = _VectorIndex(
            plan.snapshot.revision,
            [entry for entry, _ in ordered],
            tuple(digest for _, digest in ordered),
            matrix,
        )
        if not plan.cache_available:
            return index, [], set()
        return index, fresh, plan.removed

    def search(
        self,
        query: str,
        limit: int = 10,
        *,
        snapshot: RecordSnapshot | None = None,
        cancel: Event | None = None,
    ) -> list[SearchHit]:
        self._check_cancel(cancel)
        query = query.strip()
        if not query:
            return []
        if snapshot is None:
            snapshot = self.store.snapshot()
        index = self._index_for(snapshot, cancel=cancel)
        if index is None or index.matrix is None or not index.entries:
            return []
        try:
            self._check_cancel(cancel)
            vector = np.array(self.embedder.embed_query(query), dtype=np.float32)
            self._check_cancel(cancel)
            if vector.ndim != 1 or not vector.size or not np.isfinite(vector).all():
                raise ValueError(ErrorMessage.THE_QUERY_EMBEDDING_IS_INVALID)
            if vector.size != index.matrix.shape[1]:
                index = self._index_for(snapshot, expected_dim=vector.size, cancel=cancel)
                if index is None or index.matrix is None:
                    return []
            vector = _unit(vector[None, :])[0]
            scores = index.matrix @ vector
        except GenerationCancelled:
            raise
        except Exception as exc:
            if isinstance(exc, _PROGRAMMING_ERRORS):
                raise
            with self._index_lock:
                self._mark_degraded(exc)
            return []
        hits: list[SearchHit] = []
        for row in _top_rows(scores, limit):
            score = float(scores[row])
            if score <= MIN_SCORE:
                break
            entry = index.entries[row]
            hits.append(SearchHit.from_record(entry, score))
        return hits

    def _load_cache_rows(
        self, memory_ids: list[str], *, expected_dim: int | None
    ) -> dict[str, np.ndarray]:
        if self.paths is None or not memory_ids:
            return {}
        result: dict[str, np.ndarray] = {}
        dims = expected_dim
        with cache_transaction(self.paths, "vectors", write=False) as db:
            for start in range(0, len(memory_ids), 500):
                chunk = memory_ids[start : start + 500]
                placeholders = ",".join("?" * len(chunk))
                rows = db.execute(
                    f"SELECT input_digest,dimensions,vector FROM vectors WHERE model=? AND memory_id IN ({placeholders})",
                    (self._cache_id, *chunk),
                ).fetchall()
                for row in rows:
                    row_dim = row["dimensions"]
                    raw = row["vector"]
                    if (
                        not isinstance(row_dim, int)
                        or row_dim <= 0
                        or not isinstance(raw, bytes)
                        or len(raw) != row_dim * 4
                    ):
                        continue
                    if dims is not None and row_dim != dims:
                        continue
                    vec = np.frombuffer(raw, dtype="<f4").copy()
                    if not np.isfinite(vec).all():
                        continue
                    dims = row_dim
                    result[row["input_digest"]] = vec
        return result

    def _load_cache(self) -> tuple[list[str], list[str], np.ndarray | None]:
        if self.paths is None:
            return [], [], None
        with cache_transaction(self.paths, "vectors", write=False) as db:
            rows = db.execute(
                "SELECT memory_id,input_digest,dimensions,vector FROM vectors WHERE model=? ORDER BY memory_id",
                (self._cache_id,),
            ).fetchall()
        if not rows:
            return [], [], None
        ids = [row["memory_id"] for row in rows]
        dims = rows[0]["dimensions"]
        if (
            not isinstance(dims, int)
            or dims <= 0
            or any(
                r["dimensions"] != dims
                or not isinstance(r["vector"], bytes)
                or len(r["vector"]) != dims * 4
                for r in rows
            )
        ):
            record_once("degraded.vector_cache", "Invalid vector cache row.")
            return ids, [], None
        matrix = np.vstack([np.frombuffer(r["vector"], dtype="<f4") for r in rows])
        if not np.isfinite(matrix).all():
            record_once("degraded.vector_cache", "Non-finite cached vector.")
            return ids, [], None
        return ids, [r["input_digest"] for r in rows], matrix

    def _save_cache(self, entries, matrix, removed, revision):
        if self.paths is None:
            return
        # 串行发布后再核对来源的最新快照，较早完成的计算不能覆盖新内容。
        with cache_transaction(self.paths, "vectors") as db:
            if self._current_revision() != revision:
                return
            if removed:
                db.executemany(
                    "DELETE FROM vectors WHERE model=? AND memory_id=?",
                    ((self._cache_id, key) for key in removed),
                )
            if matrix is not None:
                db.executemany(
                    """INSERT INTO vectors VALUES(?,?,?,?,?) ON CONFLICT(memory_id,model) DO UPDATE SET
                    input_digest=excluded.input_digest,dimensions=excluded.dimensions,vector=excluded.vector
                    WHERE input_digest<>excluded.input_digest OR dimensions<>excluded.dimensions
                       OR vector<>excluded.vector""",
                    (
                        (
                            e.id,
                            self._cache_id,
                            digest,
                            len(v),
                            v.astype("<f4").tobytes(),
                        )
                        for (e, digest), v in zip(entries, matrix, strict=True)
                    ),
                )
