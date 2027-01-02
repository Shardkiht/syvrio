from __future__ import annotations

import hashlib
import inspect
import json
import re
from datetime import date
from itertools import zip_longest
from pathlib import Path
from threading import Event
from uuid import uuid4

from syvrio.backend.infra.base.errors import ErrorMessage, SyvrioError
from syvrio.backend.infra.base.time import utc_timestamp
from syvrio.backend.infra.persistence.paths import validate_paths
from syvrio.backend.modules.memory.models import (
    Candidate,
    CorrectionPreview,
    Entry,
    Inference,
    InferenceKind,
    MemorizeResult,
    MemoryContext,
    MemoryCorrection,
    MemoryDraft,
    MemoryUpdate,
    PendingItem,
    RecallEntry,
    TimeRange,
    pending_view,
)
from syvrio.backend.modules.sessions import open_session_query

from ....infra.config import Config, LLMConfig, RetrievalConfig, load_config, resolve_config_path
from ....infra.llm import GenerationCancelled, LiteLLMEmbedder
from ....infra.persistence.work import VaultWork
from ....infra.security.secrets import contains_secret
from ..protocols import Embedder, Retriever
from ..repo.inference import InferenceStore, source_version
from ..repo.jobs import enqueue_context_fill
from ..repo.maintenance_review import MaintenanceReviews
from ..repo.queue import PendingQueue
from ..repo.store import (
    STATUS_ACTIVE,
    STATUS_DEPRECATED,
    AuditLog,
    MemorySnapshot,
    MemoryStore,
    ProfileReader,
    normalize_text,
)
from ..retrieval import HybridRetriever, KeywordRetriever, LocalEmbedder, VectorRetriever
from .extractor import ImportExtractor
from .temporal import date_bounds, matches_context


def _build_embedder(config: RetrievalConfig) -> Embedder | None:
    """按配置构造 Embedder；后端不可用返回 None，由调用方回退 keyword。"""
    embedding = config.embedding
    if embedding.backend == "api":
        llm = LLMConfig(
            provider=embedding.provider,
            base_url=embedding.base_url,
            model=embedding.model,
            api_key_env=embedding.api_key_env,
        )
        if llm.requires_api_key() and not llm.api_key():
            return None
        return LiteLLMEmbedder(llm, query_prefix=embedding.query_prefix)
    if not LocalEmbedder.available():
        return None
    return LocalEmbedder(embedding.model, query_prefix=embedding.query_prefix)


def build_retriever(config: Config, store: MemoryStore) -> tuple[Retriever, str]:
    """按 [retrieval] 装配检索器；返回检索器和模式标签，回退时标签注明。"""
    method = (config.retrieval.method or "hybrid").strip().lower()
    keyword = KeywordRetriever(store)
    if method == "keyword":
        return keyword, "keyword"
    embedder = _build_embedder(config.retrieval)
    if embedder is None:
        return keyword, f"{method}-fallback-keyword"
    vector = VectorRetriever(store, embedder, paths=store.paths, current_revision=store.revision)
    if method == "vector":
        return vector, "vector"
    return HybridRetriever(keyword, vector), "hybrid"


class MemoryTargetError(SyvrioError, ValueError):
    """目标记忆不存在或当前状态不允许本次操作。"""


class MemoryRevisionConflict(MemoryTargetError):
    """写入时目标记忆的修订已与调用方审阅的修订不同。"""


class MemoryService:
    def __init__(
        self,
        config: Config,
        *,
        retriever: Retriever | None = None,
        config_path: Path | None = None,
    ):
        self.config = config
        self.paths = config.paths(config_path)
        validate_paths(self.paths)
        self.work = VaultWork(self.paths)
        self.store = MemoryStore(self.paths)
        self.session_query = open_session_query(self.paths)
        self.queue = PendingQueue(self.paths)
        self.maintenance_reviews = MaintenanceReviews(self)
        self.inferences = InferenceStore(self.paths)
        self.audit = AuditLog(self.paths)
        if retriever is not None:
            self.retriever: Retriever = retriever
            self.retrieval_mode = "custom"
        else:
            self.retriever, self.retrieval_mode = build_retriever(config, self.store)
        # 热更新（切模型/上下文）写回配置的路径：记住加载来源，避免写错文件或被读回旧值。
        self.config_path = config_path
        self.profile = ProfileReader(self.paths)

    def initialize_files(self) -> None:
        self.store.ensure()

    def add(
        self,
        draft: MemoryDraft,
        *,
        session_id: str | None = None,
        message_id: str | None = None,
        entry_id: str | None = None,
    ) -> Entry:
        return self.apply(draft, session_id=session_id, message_id=message_id, entry_id=entry_id)[0]

    def apply(
        self,
        add: MemoryDraft | None = None,
        updates: list[MemoryUpdate] | None = None,
        *,
        session_id: str | None = None,
        message_id: str | None = None,
        entry_id: str | None = None,
        supersedes: str | None = None,
    ) -> list[Entry]:
        draft = MemoryDraft.model_validate(add) if add is not None else None
        changes = [MemoryUpdate.model_validate(update) for update in (updates or [])]
        if draft is None and not changes:
            raise ValueError(ErrorMessage.PROVIDE_A_MEMORY_DRAFT_OR_AT_LEAST_ONE_UPDATE)
        if len({change.id for change in changes}) != len(changes):
            raise ValueError(ErrorMessage.COMBINE_UPDATES_FOR_THE_SAME_MEMORY_ID)
        with self.work.write():
            source = self._source_fields(session_id, message_id)
            result = []
            if draft is not None:
                self.validate_draft(draft)
                if supersedes is not None:
                    self.require_entry(supersedes)
                if entry_id is None and session_id is not None:
                    identity = [
                        session_id,
                        message_id,
                        self.store.topic_name(draft.topic),
                        draft.model_dump(exclude={"topic"}, exclude_none=True),
                        supersedes,
                    ]
                    key = json.dumps(identity, ensure_ascii=False, sort_keys=True).encode("utf-8")
                    entry_id = "mem-" + hashlib.sha256(key).hexdigest()[:24]
                existing = self.store.find(entry_id) if entry_id is not None else None
                if existing is None:
                    new = self.store.append(
                        draft.topic,
                        draft.text,
                        context=draft.context,
                        extra=source,
                        entry_id=entry_id,
                        supersedes=supersedes,
                    )
                else:
                    if (
                        existing.text != draft.text
                        or existing.context != draft.context
                        or self.store.topic_name(existing.topic)
                        != self.store.topic_name(draft.topic)
                        or existing.source_session_id != session_id
                        or existing.source_message_id != message_id
                        or existing.supersedes != supersedes
                    ):
                        raise ValueError(
                            ErrorMessage.THE_MEMORY_ID_ALREADY_IDENTIFIES_A_DIFFERENT_FACT
                        )
                    new = existing
                result.append(new)
            for change in changes:
                if change.context and contains_secret(change.context.model_dump_json()):
                    raise ValueError(ErrorMessage.CREDENTIALS_CANNOT_BE_STORED_IN_MEMORY_CONTEXT)
                result.append(self.store.save_revision(change.id, change))
            return result

    def validate_draft(self, draft: MemoryDraft) -> None:
        self.store.topic_name(draft.topic)
        if contains_secret(draft.model_dump_json(exclude_none=True)):
            raise ValueError(ErrorMessage.CREDENTIALS_DETECTED_THE_WRITE_WAS_BLOCKED)

    def require_entry(self, entry_id: str, *, include_deprecated: bool = False) -> Entry:
        entry = self.store.find(entry_id)
        if entry is not None and (include_deprecated or entry.status == STATUS_ACTIVE):
            return entry
        if include_deprecated:
            raise MemoryTargetError(ErrorMessage.THE_TARGET_MEMORY_DOES_NOT_EXIST)
        raise MemoryTargetError(ErrorMessage.THE_TARGET_MUST_BE_AN_ACTIVE_MEMORY)

    def memorize(self, draft: MemoryDraft, **source) -> Entry:
        return self.add(draft, **source)

    def preview_correction(
        self, entry_id: str, draft: MemoryCorrection | MemoryDraft
    ) -> CorrectionPreview:
        with self.work.read():
            old = self.require_entry(entry_id)
            patch = MemoryCorrection.model_validate(draft.model_dump(exclude_unset=True))
            if patch.expected_revision is not None and patch.expected_revision != old.revision:
                raise MemoryRevisionConflict(
                    ErrorMessage.THE_MEMORY_CHANGED_REFRESH_BEFORE_CORRECTING_IT
                )
            merged = patch.apply_to(old)
            self.validate_draft(merged)
            query = f"{old.text} {patch.text}" if patch.text else old.text
            return CorrectionPreview(merged, query)

    def session_entries(self, session_id: str) -> list[Entry]:
        """返回指定会话产生的有效记忆，供聊天上下文展示并支持同会话原地修订。"""
        return self.store.session_entries(session_id)

    def previous_revision_snapshot(
        self,
        entry_id: str,
        *,
        before_revision: int | None = None,
        session_id: str | None = None,
        current: dict | None = None,
        include_topic_moves: bool = False,
    ) -> dict | None:
        return self.store.previous_revision_snapshot(
            entry_id,
            before_revision=before_revision,
            session_id=session_id,
            current=current,
            include_topic_moves=include_topic_moves,
        )

    def superseded_snapshot(self, entry_id: str) -> dict | None:
        return self.store.superseded_snapshot(entry_id)

    def correct(
        self,
        entry_id: str,
        draft: MemoryCorrection | MemoryDraft,
        *,
        session_scoped: bool = False,
        preserve_source: bool | None = None,
        **source,
    ) -> Entry:
        with self.work.write():
            # 审核和落盘之间允许并发修改，在写事务内重新核对目标和合并结果。
            target = self.require_entry(entry_id)
            preview = self.preview_correction(entry_id, draft)
            origin = self._source_fields(source.get("session_id"), source.get("message_id"))
            if session_scoped and origin.get("session_id"):
                if target.source_session_id == origin["session_id"]:
                    # 同会话产生的条目：纯原地 UPDATE，不保留中间草稿历史版本。
                    return self.store.save_revision(
                        entry_id, preview.draft, source=origin, keep_history=False
                    )
                if preview.draft.text == target.text and preview.draft.context == target.context:
                    # 跨会话仅调整单条归属主题：原地 UPDATE，保留原 ID 与原始对话出处。
                    return self.store.save_revision(
                        entry_id, preview.draft, source=origin, preserve_source=True
                    )
                # 跨会话修改由后端自动转为「新建替代条目 + 弃用原条目」，保留原条目来源与历史。
                return self.apply(
                    preview.draft,
                    [MemoryUpdate(id=entry_id, status=STATUS_DEPRECATED)],
                    supersedes=entry_id,
                    **origin,
                )[0]
            return self.store.save_revision(
                entry_id,
                preview.draft,
                source=origin,
                preserve_source=(
                    preview.draft.text == target.text and preview.draft.context == target.context
                    if preserve_source is None
                    else preserve_source
                ),
            )

    def transition(
        self,
        entry_id: str,
        draft: MemoryDraft,
        *,
        previous_valid_to: str | None = None,
        **source,
    ) -> Entry:
        with self.work.write():
            self.require_entry(entry_id)
            changes = []
            if previous_valid_to is not None:
                changes.append(
                    MemoryUpdate(id=entry_id, context=MemoryContext(valid_to=previous_valid_to))
                )
            return self.apply(draft, changes, supersedes=entry_id, **source)[0]

    def deprecate(self, entry_id: str, *, expected_revision: int | None = None, **source) -> Entry:
        with self.work.write():
            if expected_revision is not None:
                # 手动弃用要求目标仍有效，并核对调用方审阅过的修订，避免误弃用刚被改写的事实。
                target = self.require_entry(entry_id)
                if expected_revision != target.revision:
                    raise MemoryRevisionConflict(
                        ErrorMessage.THE_MEMORY_CHANGED_REFRESH_BEFORE_DEPRECATING_IT
                    )
            return self.apply(
                updates=[MemoryUpdate(id=entry_id, status=STATUS_DEPRECATED)], **source
            )[0]

    def transition_existing(self, previous_id: str, current_id: str, end: str, start: str) -> Entry:
        """两条事实均存在时，沿用状态变化的有效期和前序关系，保留各自来源。"""
        with self.work.write():
            self.require_entry(previous_id)
            self.require_entry(current_id)
            old_boundary = MemoryContext(valid_to=end)
            new_boundary = MemoryContext(valid_from=start)
            if previous_id == current_id or date_bounds(end)[0] > date_bounds(start)[1]:
                raise MemoryTargetError(
                    ErrorMessage.CHECK_THE_ORDER_OF_THE_FACTS_AND_THEIR_EFFECTIVE_DATES
                )
            self.store.save_revision(
                previous_id, MemoryUpdate(id=previous_id, context=old_boundary)
            )
            return self.store.save_revision(
                current_id,
                MemoryUpdate(id=current_id, context=new_boundary),
                supersedes=previous_id,
            )

    def note(self, text: str, topic: str = "uncategorized") -> Entry:
        return self.add(MemoryDraft(text=text, topic=topic))

    def create_pending(
        self,
        draft: MemoryDraft,
        question: str,
        related_ids: list[str],
        *,
        session_id: str | None = None,
        message_id: str | None = None,
    ) -> PendingItem:
        draft = MemoryDraft.model_validate(draft)
        self.validate_draft(draft)
        item = PendingItem(
            **draft.model_dump(),
            question=question,
            related_ids=related_ids,
            session_id=session_id,
            message_id=message_id,
        )
        if contains_secret(item.question):
            raise ValueError(ErrorMessage.CREDENTIALS_CANNOT_BE_STORED_IN_A_PENDING_QUESTION)
        with self.work.write():
            self._source_fields(session_id, message_id)
            if any(self.store.find(key) is None for key in item.related_ids):
                raise ValueError(ErrorMessage.PENDING_REFERENCES_MUST_IDENTIFY_EXISTING_MEMORIES)
            return self.queue.add_unique(item)

    @staticmethod
    def _accepts_cancel(method) -> bool:
        try:
            parameters = inspect.signature(method).parameters.values()
        except (TypeError, ValueError):
            return False
        return any(
            parameter.name == "cancel" or parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        )

    def prepare_import(
        self,
        text: str,
        extractor=None,
        *,
        llm_config: LLMConfig | None = None,
        cancel: Event | None = None,
    ) -> tuple[tuple, list[Candidate]]:
        if cancel is not None and cancel.is_set():
            raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
        if not text.strip():
            raise ValueError(ErrorMessage.THE_IMPORT_CONTENT_IS_EMPTY)
        if extractor is None:
            formatted_topics = [
                (
                    f"{item.topic}（标题：{item.title}；说明：{item.description}）"
                    if item.description
                    else (
                        f"{item.topic}（标题：{item.title}）"
                        if item.title and item.title != item.topic.rsplit("/", 1)[-1]
                        else item.topic
                    )
                )
                for item in self.store.topics()
            ]
            extractor = ImportExtractor(llm_config or self.config.llm, topics=formatted_topics)
        # 提取过程可能调用远程供应商，接受草稿前再次核验证据。
        for _ in range(3):
            if cancel is not None and cancel.is_set():
                raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
            version = self.evidence_version(include_pending=True)
            evidence = {
                "memories": [item.model_dump(exclude_none=True) for item in self.recall(text)],
                "pending": [pending_view(item) for item in self.pending()],
            }
            context = json.dumps(evidence, ensure_ascii=False)
            if cancel is not None and self._accepts_cancel(extractor.extract):
                result = extractor.extract(text, context, cancel=cancel)
            else:
                result = extractor.extract(text, context)
            if cancel is not None and cancel.is_set():
                raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
            candidates = result.memories
            if self.evidence_version(include_pending=True) == version:
                return version, candidates
        raise ValueError(ErrorMessage.MEMORY_CHANGED_DURING_DOCUMENT_REVIEW_RETRY_THE_IMPORT)

    def import_text(
        self,
        text: str,
        *,
        dry_run: bool = False,
        extractor=None,
    ) -> MemorizeResult:
        version, candidates = self.prepare_import(text, extractor)
        return self.apply_import(candidates, version, dry_run=dry_run)

    def apply_import(
        self,
        candidates: list[Candidate],
        version: tuple,
        *,
        dry_run: bool = False,
        session_id: str | None = None,
        message_id: str | None = None,
    ) -> MemorizeResult:
        with self.work.read() if dry_run else self.work.write():
            if self.evidence_version(include_pending=True) != version:
                raise ValueError(
                    ErrorMessage.MEMORY_CHANGED_AFTER_DOCUMENT_REVIEW_REQUEST_FRESH_EVIDENCE
                )
            return self._import_candidates(candidates, dry_run, session_id, message_id)

    def _import_candidates(
        self,
        candidates: list[Candidate],
        dry_run: bool,
        session_id: str | None,
        message_id: str | None,
    ) -> MemorizeResult:
        result = MemorizeResult([], [], [], [])
        existing = {
            (entry.text, entry.context.model_dump_json() if entry.context else None)
            for entry in self.store.entries()
        }
        for item in candidates:
            draft = MemoryDraft(**item.model_dump(include={"text", "topic", "context"}))
            try:
                self.validate_draft(draft)
            except ValueError as exc:
                result.blocked.append(str(exc))
                continue
            identity = (draft.text, draft.context.model_dump_json() if draft.context else None)
            if identity in existing:
                result.duplicates.append(draft.text)
                continue
            if item.question:
                if contains_secret(item.question) or any(
                    self.store.find(key) is None for key in item.related_ids
                ):
                    result.blocked.append("Invalid pending question or memory reference.")
                    continue
                pending = (
                    PendingItem(
                        **draft.model_dump(), question=item.question, related_ids=item.related_ids
                    )
                    if dry_run
                    else self.create_pending(
                        draft,
                        item.question,
                        item.related_ids,
                        session_id=session_id,
                        message_id=message_id,
                    )
                )
                result.queued.append(pending)
            else:
                preview = (
                    Entry(
                        id="preview",
                        text=draft.text,
                        topic=draft.topic,
                        timestamp=utc_timestamp(),
                        context=draft.context,
                    )
                    if dry_run
                    else self.add(draft, session_id=session_id, message_id=message_id)
                )
                result.admitted.append(preview)
            existing.add(identity)
        return result

    def dream_version(self) -> tuple[int, ...]:
        return self.store.revisions("inferences", "memories")

    def evidence_version(self, *, include_pending: bool = False) -> tuple:
        return (
            self.store.revisions("memories", "candidates")
            if include_pending
            else self.store.revisions("memories")
        )

    def propose_inference(
        self,
        text: str,
        source_ids: list[str],
        kind: InferenceKind,
        *,
        evidence_commit: int | None = None,
    ) -> Inference:
        item, _ = self.propose_inference_with_status(
            text, source_ids, kind, evidence_commit=evidence_commit
        )
        return item

    def propose_inference_with_status(
        self,
        text: str,
        source_ids: list[str],
        kind: InferenceKind,
        *,
        evidence_commit: int | None = None,
    ) -> tuple[Inference, bool]:
        text = text.strip()
        if not text or contains_secret(text) or contains_secret(kind):
            raise ValueError(ErrorMessage.INFERENCE_TEXT_AND_KIND_MUST_BE_NONEMPTY_AND_FREE_OF)
        stamp = utc_timestamp()
        item = Inference(
            id="inf-" + uuid4().hex,
            text=text,
            kind=kind.strip(),
            source_ids=source_ids,
            created_at=stamp,
            updated_at=stamp,
        )
        with self.work.write():
            if evidence_commit is None:
                for key in item.source_ids:
                    self.require_entry(key)
                evidence_commit = self.store.evidence_commit()
            versions = self.store.evidence_sources(item.source_ids, evidence_commit)
            if set(versions) != set(item.source_ids):
                raise ValueError(ErrorMessage.UNKNOWN_SOURCE_MEMORY_IN_THE_SELECTED_REVISION)
            item.source_versions = versions
            anchor = item.source_ids[0]
            normalized = normalize_text(item.text)
            for key, candidate_text in self.inferences.candidates_for_source(
                item.kind, anchor, versions[anchor]
            ):
                if normalize_text(candidate_text) == normalized:
                    record = self.inferences.get(key)
                    if record is not None and record.source_versions == versions:
                        return record, False
            self.inferences.add(item)
            return item, True

    def list_inferences(self) -> list[Inference]:
        return self.inferences.all()

    def review_inference(
        self, inference_id: str, action: str, text: str | None = None
    ) -> Inference:
        if action not in {"confirm", "reject", "correct"}:
            raise ValueError(ErrorMessage.ACTION_MUST_BE_CONFIRM_REJECT_OR_CORRECT)
        with self.work.write():
            old = self.inferences.get(inference_id)
            if old is None:
                raise KeyError(ErrorMessage.INFERENCE_NOT_FOUND)
            target = "confirmed" if action == "confirm" else "deprecated"
            if action != "correct" and old.status == target:
                return old
            if old.status == "deprecated":
                raise ValueError(ErrorMessage.THIS_INFERENCE_IS_DEPRECATED)
            stamp = utc_timestamp()
            updated = old.model_copy(update={"status": target, "updated_at": stamp})
            if action == "correct":
                content = (text or "").strip()
                if not content or contains_secret(content):
                    raise ValueError(ErrorMessage.THE_CORRECTION_IS_EMPTY_OR_CONTAINS_CREDENTIALS)
                if content == old.text:
                    return old
                if any(self.store.find(key) is None for key in old.source_ids):
                    raise ValueError(ErrorMessage.AN_INFERENCE_SOURCE_IS_UNAVAILABLE)
                replacement = old.model_copy(
                    update={
                        "id": "inf-" + uuid4().hex,
                        "text": content,
                        "status": "confirmed",
                        "created_at": stamp,
                        "updated_at": stamp,
                    }
                )
                self.inferences.record(updated, replacement)
                return replacement
            self.inferences.record(updated)
            return updated

    def current_field(
        self, query: str, *, snapshot: MemorySnapshot | None = None
    ) -> RecallEntry | None:
        if len(query) > 24:
            return None
        keyword = (
            self.retriever.keyword
            if isinstance(self.retriever, HybridRetriever)
            else self.retriever
        )
        if not isinstance(keyword, KeywordRetriever):
            return None
        entry = keyword.unique_field(query, snapshot=snapshot)
        if entry is None:
            return None
        context = entry.context
        today = date.today()
        if context and (
            (context.valid_from and date_bounds(context.valid_from)[0] > today)
            or (context.valid_to and date_bounds(context.valid_to)[1] < today)
        ):
            return None
        return entry.as_recall(context)

    def active_retrieval_mode(self) -> str:
        """降级期间如实报告实际检索模式：混合检索回退关键词，纯向量降级标注 vector-degraded。"""
        mode = self.retrieval_mode
        if getattr(self.retriever, "degraded", False):
            if isinstance(self.retriever, HybridRetriever):
                return f"{mode}-fallback-keyword"
            if mode == "vector":
                return "vector-degraded"
        return mode

    def recall(
        self,
        query: str,
        limit: int | None = None,
        *,
        time_range: TimeRange | dict | None = None,
        location: str | None = None,
        emotion: str | None = None,
        original_query: str = "",
        cancel=None,
    ) -> list[RecallEntry]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError(ErrorMessage.PROVIDE_A_NONEMPTY_RECALL_QUERY)
        if limit is None:
            limit = self.config.retrieval.default_limit
        if type(limit) is not int or limit < 1:
            raise ValueError(ErrorMessage.RECALL_LIMIT_MUST_BE_A_POSITIVE_INTEGER)
        period = TimeRange.model_validate(time_range) if time_range is not None else None
        snapshot = self.store.snapshot()
        if not (period or location or emotion or original_query):
            if exact := self.current_field(query, snapshot=snapshot):
                return [exact]
        entries = snapshot.by_id
        has_filter = bool(period or location or emotion)
        depth = max(len(entries), limit) if has_filter else limit
        cancel_kwargs = (
            {"cancel": cancel}
            if cancel is not None and self._accepts_cancel(self.retriever.search)
            else {}
        )
        hits = self.retriever.search(query, depth, snapshot=snapshot, **cancel_kwargs)
        if original_query and original_query != query:
            original = self.retriever.search(
                original_query, depth, snapshot=snapshot, **cancel_kwargs
            )
            combined = {hit.id: hit for hit in original if hit.matched_field}
            for pair in zip_longest(hits, original):
                for hit in pair:
                    if hit is not None:
                        combined.setdefault(hit.id, hit)
            hits = list(combined.values())
        results = []
        for hit in hits:
            entry = entries.get(hit.id)
            if entry is None:
                continue
            context = entry.context
            if (period or location or emotion) and not matches_context(
                context,
                period.start if period else None,
                period.end if period else None,
                location,
                emotion,
            ):
                continue
            results.append(entry.as_recall(context))
            if len(results) == limit:
                break
        return results

    def current_facts(self) -> list[Entry]:
        return self.store.entries()

    def read_topic(self, topic: str) -> dict:
        logical, matches = self.store.read_topic(topic)
        meta = self.store.topic_metadata(logical)
        return {
            "topic": logical,
            "title": meta["title"],
            **({"description": meta["description"]} if meta["description"] else {}),
            "entries": [entry.as_recall().model_dump(exclude_none=True) for entry in matches],
        }

    def pending(self) -> list[PendingItem]:
        return self.queue.all()

    def approve(self, item_id: str, text_override: str | None = None) -> Entry:
        entry_id = "mem-" + hashlib.sha256(("pending:" + item_id).encode("utf-8")).hexdigest()[:24]
        with self.work.write():
            item = self.queue.get(item_id)
            if item is None:
                entry = self.store.find(entry_id)
                if entry is None:
                    raise KeyError(ErrorMessage.PENDING_ITEM_NOT_FOUND.format(item_id))
                if text_override is not None and text_override.strip() != entry.text:
                    raise ValueError(
                        ErrorMessage.THIS_PENDING_ITEM_WAS_ALREADY_APPROVED_WITH_DIFFERENT_TEXT
                    )
                return entry
            text = item.text if text_override is None else text_override.strip()
            edited = text != item.text
            draft = MemoryDraft(
                topic=item.topic, text=text, context=None if edited else item.context
            )
            entry = self.add(
                draft, session_id=item.session_id, message_id=item.message_id, entry_id=entry_id
            )
            self.queue.resolve(item_id, "approved")
            if edited:
                enqueue_context_fill(self.paths, entry.id, source_version(entry))
            return entry

    def reject(self, item_id: str) -> PendingItem:
        with self.work.write():
            item = self.queue.resolve(item_id, "rejected")
            if item is None:
                raise KeyError(ErrorMessage.PENDING_ITEM_NOT_FOUND.format(item_id))
            return item

    def topics(self) -> list[dict]:
        return [topic.model_dump() for topic in self.store.topics()]

    def topic_catalog(self) -> list[dict]:
        """供模型归类参考的精简主题目录（含标题、收录说明与条目数）。"""
        return [
            {
                "topic": item.topic,
                "title": item.title,
                **({"description": item.description} if item.description else {}),
                "entries": item.entries,
            }
            for item in self.store.topics()
        ]

    def update_topic(
        self,
        topic: str,
        *,
        title: str,
        description: str = "",
        category: str | None = None,
    ) -> dict:
        with self.work.write():
            return self.store.update_topic(
                topic, title=title, description=description, category=category
            ).model_dump()

    def merge_topic(self, source: str, target: str) -> dict:
        with self.work.write():
            return self.store.merge_topic(source, target)

    def memory_referencing_session(self, session_id: str) -> str | None:
        return self.store.first_source_reference(session_id)

    def _source_fields(self, session_id: str | None, message_id: str | None) -> dict[str, str]:
        if not session_id and not message_id:
            return {}
        if not session_id or not message_id:
            raise ValueError(ErrorMessage.A_SESSION_SOURCE_NEEDS_BOTH_A_SESSION_AND_A_USER)
        try:
            self.session_query.user_message(session_id, message_id, active_only=True)
        except (KeyError, ValueError, OSError) as exc:
            raise ValueError(
                ErrorMessage.THE_SOURCE_USER_MESSAGE_IS_UNAVAILABLE_NO_MEMORY_WAS_WRITTEN
            ) from exc
        return {"session_id": session_id, "message_id": message_id}

    def read_memory_source(self, memory_id: str, commit_id: int | None = None) -> dict:
        if not isinstance(memory_id, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:-]*", memory_id
        ):
            raise ValueError(ErrorMessage.INVALID_MEMORY_ID)
        with self.work.read():
            if commit_id is None:
                entry = self.store.find(memory_id)
                if entry is None:
                    raise KeyError(ErrorMessage.MEMORY_NOT_FOUND)
                session_id, message_id = entry.source_session_id, entry.source_message_id
            else:
                session_id, message_id = self.store.version_origin(memory_id, commit_id)
            if not session_id and not message_id:
                return {
                    "status": "no_session_source",
                    "memory_id": memory_id,
                    "message": "无对应会话来源",
                }
            if not session_id or not message_id:
                raise ValueError(ErrorMessage.MEMORY_HAS_AN_INCOMPLETE_SESSION_SOURCE)
            try:
                message = self.session_query.user_message(session_id, message_id)
            except (KeyError, ValueError, OSError) as exc:
                raise ValueError(ErrorMessage.THE_ORIGINAL_SOURCE_MESSAGE_IS_UNAVAILABLE) from exc
            return {"status": "found", "memory_id": memory_id, "message": message}

    def topic_entries(self, topic: str) -> list[Entry]:
        return self.store.entries(topic)

    def status(self) -> dict:
        return {
            "vault": str(self.config.vault),
            **self.store.counts(),
            "retrieval": self.active_retrieval_mode(),
        }


def get_service(
    config_path: Path | None = None,
    *,
    retriever: Retriever | None = None,
) -> MemoryService:
    resolved = resolve_config_path(Path(config_path) if config_path else None)
    config = load_config(resolved)
    return MemoryService(config, retriever=retriever, config_path=resolved)
