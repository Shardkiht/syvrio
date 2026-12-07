from __future__ import annotations

import hashlib
import heapq
import logging
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from threading import Lock
from unicodedata import normalize

from syvrio.backend.infra.observability.diagnostics import record_once
from syvrio.backend.infra.persistence.cache_database import cache_transaction
from syvrio.backend.modules.retrieval.models import SearchHit
from syvrio.backend.modules.retrieval.protocols import RecordSnapshot, RecordSource, SearchRecord
from syvrio.backend.shared.paths import SyvrioPaths

from .matching import short_field

try:
    import jieba

    jieba.setLogLevel(logging.ERROR)
except ImportError:  # pragma: no cover - 依赖缺失时退回字符二元组
    jieba = None


def _is_word(token: str) -> bool:
    return any(char.isalnum() or "\u4e00" <= char <= "\u9fff" for char in token)


# 封闭的虚词表：这类词几乎无检索信号，却让任何查询都能虚匹配出低分结果，
# 混合检索时这些噪声条目会被 RRF 当成"两路都出现"而放大（evals/ 有量化对比）。
STOPWORDS = frozenset(
    "的 了 着 是 在 我 你 他 她 它 我们 你们 他们 和 与 就 也 都 而 及 或 等 啊 呢 吧 吗 呀 嘛".split()
)
_TOKENIZER_VERSION = (
    f"{'jieba' if jieba is not None else 'bigram'}:"
    f"{hashlib.blake2b(' '.join(sorted(STOPWORDS)).encode(), digest_size=6).hexdigest()}"
)


def _text_digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).hexdigest()


@lru_cache(maxsize=4096)
def tokenize(text: str) -> tuple[str, ...]:
    if jieba is not None:
        tokens = [token.strip().lower() for token in jieba.lcut_for_search(text)]
    else:
        lowered = text.lower()
        tokens = [lowered[index : index + 2] for index in range(max(1, len(lowered) - 1))]
    return tuple(token for token in tokens if token and _is_word(token) and token not in STOPWORDS)


def _field_key(text: str) -> str:
    return " ".join(normalize("NFKC", text).casefold().split())


def _query_field_labels(query: str, fields: Mapping[str, object]) -> set[str]:
    """匹配完整标签区间，忽略嵌套在更长标签中的短标签。"""
    query = _field_key(query)
    if jieba is not None:
        tokens = tuple(jieba.tokenize(query))
        starts = sorted({start for _, start, _ in tokens})
        ends = sorted({end for _, _, end in tokens})
    else:  # pragma: no cover - jieba 是必需依赖
        tokens = tuple(re.finditer(r"[^\W_]+|[^\w\s]", query))
        starts = sorted({token.start() for token in tokens})
        ends = sorted({token.end() for token in tokens})
    spans = []
    for start in starts:
        for end in ends:
            if end <= start:
                continue
            label = query[start:end]
            if label in fields:
                spans.append((start, end, label))
    selected: set[str] = set()
    covered: set[int] = set()
    for start, end, label in sorted(spans, key=lambda span: (span[0] - span[1], span[0])):
        positions = range(start, end)
        if covered.isdisjoint(positions):
            selected.add(label)
            covered.update(positions)
    return selected


def _lookup_fields(
    query: str,
    labels: set[str],
    fields: Mapping[str, Iterable[str]],
    by_id: Mapping[str, SearchRecord],
) -> dict[str, str]:
    """优先精确匹配字段查询，并为上下文限定词提供证据。"""
    query = _field_key(query).rstrip("?.!。！？")
    if not labels:
        return {}
    remaining = re.sub("|".join(map(re.escape, sorted(labels, key=len, reverse=True))), "", query)
    if re.fullmatch(r"(?:\s|和|与|及|、|,|，|\band\b)*", remaining):
        return {entry_id: label for label in labels for entry_id in fields[label]}

    first, *rest = query.split()
    personal_question = first.startswith("我") and (
        "什么" in first or re.fullmatch(r"我多大(?:了)?", first) is not None
    )
    result: dict[str, str] = {}
    for label in labels:
        lookup = rf"(?:请问\s*)?(?:我的?|我用的|我指的是|用户|本人|find my |what is my )?{re.escape(label)}"
        lookup += r"(?:是什么|是啥|是多少|是哪个|是哪里|叫什么|有多少)?"
        if (
            re.fullmatch(lookup, query)
            or re.fullmatch(lookup, first)
            or (personal_question and label in rest)
        ):
            result.update((entry_id, label) for entry_id in fields[label])
            continue
        suffix = f"的{label}"
        if query.endswith(suffix):
            qualifier = query[: -len(suffix)]
            result.update(
                (entry_id, label)
                for entry_id in fields[label]
                if qualifier and qualifier in _field_key(by_id[entry_id].index_text)
            )
    return result


class _DocEntry:
    __slots__ = ("field_key", "index_text", "length", "lowered_index_text", "text", "tf")

    def __init__(self, text: str, index_text: str, tokens: Sequence[str] | None = None):
        self.text = text
        self.index_text = index_text
        self.lowered_index_text = index_text.lower()
        resolved = tokenize(index_text) if tokens is None else tokens
        self.tf: dict[str, int] = dict(Counter(resolved))
        self.length = len(resolved)
        field = short_field(text)
        self.field_key = _field_key(field[0]) if field else None


def _score_postings(
    query_tokens: Sequence[str],
    postings: Mapping[str, Mapping[str, int]],
    doc_lengths: Mapping[str, int],
    corpus_size: int,
    total_len: int,
    k1: float,
    b: float,
) -> dict[str, float]:
    if not corpus_size or not total_len:
        return {}
    avgdl = total_len / corpus_size
    k1_plus_1 = k1 + 1.0
    one_minus_b = 1.0 - b
    scores: dict[str, float] = {}
    for token in query_tokens:
        doc_tfs = postings.get(token)
        if not doc_tfs:
            continue
        df = len(doc_tfs)
        # Okapi 的负 IDF 会让小库的相关结果全部被过滤；使用正值的平滑 IDF。
        idf = math.log1p((corpus_size - df + 0.5) / (df + 0.5))
        for entry_id, tf in doc_tfs.items():
            denom = tf + k1 * (one_minus_b + b * doc_lengths[entry_id] / avgdl)
            scores[entry_id] = scores.get(entry_id, 0.0) + idf * (tf * k1_plus_1) / denom
    return scores


class KeywordRetriever[Record: SearchRecord]:
    def __init__(self, store: RecordSource[Record], k1: float = 1.5, b: float = 0.75):
        self.store = store
        self.k1 = k1
        self.b = b
        self._index_lock = Lock()
        self._entries: Sequence[Record] = []
        self._by_id: dict[str, Record] = {}
        self._id_to_index: dict[str, int] = {}
        self._committed_docs: dict[str, _DocEntry] = {}
        self._doc_lengths: dict[str, int] = {}
        self._postings: dict[str, dict[str, int]] = {}
        self._field_ids: dict[str, set[str]] = {}
        self._total_len = 0
        self._revision = -1
        # 按 id + (text, index_text) 校验的纯解析缓存，可安全被写事务/旧快照复用。
        self._doc_cache: dict[str, _DocEntry] = {}
        paths = getattr(store, "paths", None)
        self._cache_paths: SyvrioPaths | None = paths if isinstance(paths, SyvrioPaths) else None
        self._cache_available = self._cache_paths is not None

    def _load_token_cache(self) -> dict[str, tuple[str, str]]:
        if not self._cache_available or self._cache_paths is None:
            return {}
        try:
            with cache_transaction(self._cache_paths, "keyword-tokens", write=False) as db:
                return {
                    row[0]: (row[1], row[2])
                    for row in db.execute(
                        "SELECT memory_id, text_digest, tokens FROM keyword_tokens WHERE tokenizer_version=?",
                        (_TOKENIZER_VERSION,),
                    )
                }
        except Exception as exc:
            record_once("degraded.keyword_cache", exc)
            self._cache_available = False
            return {}

    def _save_token_cache(
        self, upserts: Sequence[tuple[str, str, str]], removed: Sequence[str]
    ) -> None:
        if (not upserts and not removed) or not self._cache_available or self._cache_paths is None:
            return
        try:
            with cache_transaction(self._cache_paths, "keyword-tokens") as db:
                if removed:
                    db.executemany(
                        "DELETE FROM keyword_tokens WHERE memory_id=?",
                        ((eid,) for eid in removed),
                    )
                if upserts:
                    db.executemany(
                        """INSERT INTO keyword_tokens(memory_id, tokenizer_version, text_digest, tokens)
                        VALUES(?, ?, ?, ?)
                        ON CONFLICT(memory_id) DO UPDATE SET
                            tokenizer_version=excluded.tokenizer_version,
                            text_digest=excluded.text_digest,
                            tokens=excluded.tokens""",
                        (
                            (eid, _TOKENIZER_VERSION, digest, encoded)
                            for eid, digest, encoded in upserts
                        ),
                    )
        except Exception as exc:
            record_once("degraded.keyword_cache", exc)
            self._cache_available = False

    def _get_or_parse_doc(
        self, entry: SearchRecord, *, tokens: Sequence[str] | None = None
    ) -> _DocEntry:
        cached = self._doc_cache.get(entry.id)
        if (
            cached is not None
            and cached.index_text == entry.index_text
            and cached.text == entry.text
        ):
            return cached
        doc = _DocEntry(entry.text, entry.index_text, tokens=tokens)
        self._doc_cache[entry.id] = doc
        return doc

    def _add_committed_doc(self, entry_id: str, doc: _DocEntry) -> None:
        self._committed_docs[entry_id] = doc
        self._doc_lengths[entry_id] = doc.length
        self._total_len += doc.length
        for token, tf in doc.tf.items():
            bucket = self._postings.get(token)
            if bucket is None:
                self._postings[token] = {entry_id: tf}
            else:
                bucket[entry_id] = tf
        if doc.field_key is not None:
            bucket = self._field_ids.get(doc.field_key)
            if bucket is None:
                self._field_ids[doc.field_key] = {entry_id}
            else:
                bucket.add(entry_id)

    def _remove_committed_doc(self, entry_id: str) -> None:
        doc = self._committed_docs.pop(entry_id)
        self._doc_lengths.pop(entry_id)
        self._total_len -= doc.length
        for token in doc.tf:
            bucket = self._postings[token]
            del bucket[entry_id]
            if not bucket:
                del self._postings[token]
        if doc.field_key is not None:
            bucket = self._field_ids[doc.field_key]
            bucket.discard(entry_id)
            if not bucket:
                del self._field_ids[doc.field_key]

    def _sync_committed(self, snapshot: RecordSnapshot[Record]) -> bool:
        """若 snapshot 是当前或更新的已提交版本，增量同步主倒排索引并返回 True。"""
        if snapshot.revision is None:
            return False
        if snapshot.revision == self._revision:
            return True
        if snapshot.revision < self._revision:
            return False

        entries = snapshot.records
        cold_start = self._revision < 0
        disk_cache = self._load_token_cache() if cold_start else {}
        upserts: list[tuple[str, str, str]] = []
        removed: list[str] = []
        by_id: dict[str, Record] = {}
        id_to_index: dict[str, int] = {}
        existing_seen = 0
        for index, entry in enumerate(entries):
            eid = entry.id
            if eid in by_id:
                continue
            by_id[eid] = entry
            id_to_index[eid] = index
            prev = self._committed_docs.get(eid)
            if prev is None:
                parsed_tokens: Sequence[str] | None = None
                digest = _text_digest(entry.index_text) if self._cache_available else ""
                if cold_start and self._cache_available:
                    cached_row = disk_cache.get(eid)
                    if cached_row is not None and cached_row[0] == digest:
                        parsed_tokens = cached_row[1].split("\n") if cached_row[1] else ()
                if parsed_tokens is None and self._cache_available:
                    fresh_tokens = tokenize(entry.index_text)
                    doc = self._get_or_parse_doc(entry, tokens=fresh_tokens)
                    upserts.append((eid, digest, "\n".join(fresh_tokens)))
                else:
                    doc = self._get_or_parse_doc(entry, tokens=parsed_tokens)
                self._add_committed_doc(eid, doc)
            else:
                existing_seen += 1
                if prev.index_text != entry.index_text or prev.text != entry.text:
                    self._remove_committed_doc(eid)
                    if self._cache_available:
                        fresh_tokens = tokenize(entry.index_text)
                        doc = self._get_or_parse_doc(entry, tokens=fresh_tokens)
                        upserts.append(
                            (eid, _text_digest(entry.index_text), "\n".join(fresh_tokens))
                        )
                    else:
                        doc = self._get_or_parse_doc(entry)
                    self._add_committed_doc(eid, doc)

        if existing_seen < len(self._committed_docs):
            for stale_id in list(self._committed_docs.keys() - by_id.keys()):
                self._remove_committed_doc(stale_id)
                removed.append(stale_id)
        if cold_start and disk_cache:
            for stale_id in disk_cache.keys() - by_id.keys():
                removed.append(stale_id)
        if len(self._doc_cache) > len(self._committed_docs):
            for stale_id in list(self._doc_cache.keys() - self._committed_docs.keys()):
                del self._doc_cache[stale_id]

        self._entries = entries
        self._by_id = by_id
        self._id_to_index = id_to_index
        self._revision = snapshot.revision
        self._save_token_cache(upserts, removed)
        return True

    def unique_field(
        self, field: str, *, snapshot: RecordSnapshot[Record] | None = None
    ) -> Record | None:
        snap = snapshot if snapshot is not None else self.store.snapshot()
        key = _field_key(field)
        with self._index_lock:
            if self._sync_committed(snap):
                ids = self._field_ids.get(key)
                return self._by_id[next(iter(ids))] if ids and len(ids) == 1 else None
            matched: Record | None = None
            for entry in snap.records:
                if self._get_or_parse_doc(entry).field_key == key:
                    if matched is not None:
                        return None
                    matched = entry
            return matched

    def search(
        self, query: str, limit: int = 10, *, snapshot: RecordSnapshot[Record] | None = None
    ) -> list[SearchHit]:
        query = query.strip()
        if not query or limit <= 0:
            return []
        snap = snapshot if snapshot is not None else self.store.snapshot()
        query_tokens = tokenize(query)
        if not query_tokens:
            return []

        lowered = query.lower()
        with self._index_lock:
            if self._sync_committed(snap):
                entries = self._entries
                if not entries or not self._total_len:
                    return []
                scores = _score_postings(
                    query_tokens,
                    self._postings,
                    self._doc_lengths,
                    len(entries),
                    self._total_len,
                    self.k1,
                    self.b,
                )
                labels = _query_field_labels(query, self._field_ids) if self._field_ids else set()
                fields = _lookup_fields(query, labels, self._field_ids, self._by_id)
                id_to_index = self._id_to_index
                docs = self._committed_docs
            else:
                entries = snap.records
                if not entries:
                    return []
                query_set = set(query_tokens)
                postings: dict[str, dict[str, int]] = {}
                doc_lengths: dict[str, int] = {}
                field_ids: dict[str, set[str]] = {}
                by_id: dict[str, Record] = {}
                id_to_index = {}
                docs = {}
                total_len = 0
                for index, entry in enumerate(entries):
                    eid = entry.id
                    if eid in by_id:
                        continue
                    by_id[eid] = entry
                    id_to_index[eid] = index
                    doc = self._get_or_parse_doc(entry)
                    docs[eid] = doc
                    doc_lengths[eid] = doc.length
                    total_len += doc.length
                    for token in query_set:
                        if tf := doc.tf.get(token):
                            postings.setdefault(token, {})[eid] = tf
                    if doc.field_key is not None:
                        field_ids.setdefault(doc.field_key, set()).add(eid)
                if not total_len:
                    return []
                scores = _score_postings(
                    query_tokens,
                    postings,
                    doc_lengths,
                    len(entries),
                    total_len,
                    self.k1,
                    self.b,
                )
                labels = _query_field_labels(query, field_ids) if field_ids else set()
                fields = _lookup_fields(query, labels, field_ids, by_id)

            candidate_ids = scores.keys() | fields.keys()
            if candidate_ids:
                candidates = (
                    (exact, total, id_to_index[eid])
                    for eid in candidate_ids
                    for exact in (eid in fields,)
                    for total in (
                        scores.get(eid, 0.0)
                        + (2.0 if lowered in docs[eid].lowered_index_text else 0.0),
                    )
                    if exact or total > 0
                )
            else:
                # 无词项或字段命中时保留子串兜底（如英文子串/版本号），复用预小写文本避免逐条分配。
                candidates = (
                    (False, 2.0, index)
                    for eid, index in id_to_index.items()
                    if lowered in docs[eid].lowered_index_text
                )
            ranked = heapq.nlargest(limit, candidates)

        return [
            SearchHit.from_record(
                entries[index],
                max(float(score), 0.0),
                fields.get(entries[index].id, ""),
            )
            for exact, score, index in ranked
        ]
