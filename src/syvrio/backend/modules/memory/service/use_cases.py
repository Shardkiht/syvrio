"""记忆、待确认、推断审查、导入与画像读取用例。"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sized
from pathlib import Path
from typing import Literal

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.modules.memory.models import (
    ImportChunkProgress,
    ImportDocument,
    ImportResult,
    InferenceReview,
    MemoryContextPatch,
    MemoryCorrection,
    MemoryDraft,
    PendingSnapshot,
    ProfileSnapshot,
)
from syvrio.backend.modules.sessions import safe_markdown_filename

from ....infra.persistence.documents import DocumentError, read_document
from ..repo.soul import (
    DEFAULT_PERSONA as DEFAULT_PERSONA,
)
from ..repo.soul import (
    SOUL_MAX_TOKENS as SOUL_MAX_TOKENS,
)
from ..repo.soul import (
    ensure_soul_initialized as ensure_soul_initialized,
)
from ..repo.soul import (
    is_vault_initialized as is_vault_initialized,
)
from ..repo.soul import (
    load_persona as load_persona,
)
from ..repo.soul import (
    read_soul_document as read_soul_document,
)
from ..repo.soul import (
    save_soul_document as save_soul_document,
)
from .core import MemoryService
from .export import format_documents_markdown
from .extractor import split_chunks


def _context_values(context: object) -> list[str]:
    """展开上下文中的可见文本值（时间、地点、感受），不把字段名当作检索内容。"""
    if context is None:
        return []
    data = context.model_dump(exclude_none=True) if hasattr(context, "model_dump") else context
    values: list[str] = []

    def collect(value: object) -> None:
        if isinstance(value, dict):
            for item in value.values():
                collect(item)
        elif value is not None:
            text = str(value).strip()
            if text:
                values.append(text)

    collect(data)
    return values


def _searchable_text(record: object) -> str:
    parts = [str(getattr(record, "text", "") or "")]
    parts.extend(_context_values(getattr(record, "context", None)))
    return " ".join(parts).lower()


class MemoryUseCases:
    def __init__(self, service: MemoryService) -> None:
        self.service = service

    # 待确认记忆

    def pending(self) -> PendingSnapshot:
        return PendingSnapshot(list(self.service.pending()))

    def pending_count(self) -> int:
        return self.service.queue.count()

    def browse_pending(
        self, query: str = "", after: int = 0, limit: int = 30, topic: str = ""
    ) -> dict:
        return self.service.queue.browse_page(query, after, limit, topic=topic)

    def pending_item(self, item_id: str):
        return self.service.queue.get(item_id)

    def pending_evidence(self, item_id: str) -> dict:
        item = self.pending_item(item_id)
        if item is None:
            raise KeyError(item_id)
        source = None
        state = "unrecorded"
        if item.session_id and item.message_id:
            try:
                source = self.service.session_query.review_source(item.session_id, item.message_id)
                state = "found"
            except (KeyError, ValueError):
                state = "unavailable"
        related = self._source_texts(set(item.related_ids))
        return {
            "state": state,
            "source": source,
            "related": [{"id": key, "text": related.get(key)} for key in item.related_ids],
        }

    def approve(self, item_id: str, text_override: str | None = None):
        return self.service.approve(item_id, text_override=text_override)

    def reject(self, item_id: str):
        return self.service.reject(item_id)

    # 推断

    def inference_count(self, status: str = "") -> int:
        return self.service.inferences.count(status)

    def browse_inferences(
        self,
        status: str = "",
        query: str = "",
        after: str = "",
        limit: int = 30,
        topic: str = "",
    ) -> dict:
        return self.service.inferences.browse_page(status, query, after, limit, topic=topic)

    def resolve_inference(self, item_id: str, action: str, text: str | None = None):
        return self.service.review_inference(item_id, action, text)

    def load_inference_review(self, *, include_sources: bool = True) -> InferenceReview:
        items = self.service.list_inferences()
        versions = (
            {pair for item in items for pair in item.source_versions.items()}
            if include_sources
            else set()
        )
        return InferenceReview(items, self.service.store.version_texts(versions))

    def review_inference(
        self, item_id: str, action: str, text: str | None = None, *, include_sources: bool = True
    ) -> InferenceReview:
        updated = self.service.review_inference(item_id, action, text)
        review = self.load_inference_review(include_sources=include_sources)
        feedback = {
            "confirm": "Confirmed.",
            "reject": "Rejected.",
            "correct": "Edit saved as a confirmed inference."
            if updated.id != item_id
            else "No changes.",
        }.get(action)
        return InferenceReview(
            review.items,
            review.sources,
            action=action,
            updated_id=updated.id,
            feedback=feedback,
        )

    def _source_texts(self, source_ids: set[str]) -> dict[str, str]:
        return self.service.store.source_texts(source_ids)

    # 主题

    def topics(self) -> list[dict]:
        return self.service.topics()

    def topic_directory(self) -> list[dict]:
        return self.service.store.topic_directory()

    def update_topic(
        self,
        topic: str,
        *,
        title: str,
        description: str = "",
        category: str | None = None,
    ) -> dict:
        return self.service.update_topic(
            topic, title=title, description=description, category=category
        )

    def merge_topic(self, source: str, target: str) -> dict:
        return self.service.merge_topic(source, target)

    def topic_entries(self, topic: str):
        return self.service.topic_entries(topic)

    def browse_memories(self, topic: str, query: str, after: str, limit: int) -> dict:
        return self.service.store.browse_page(topic, query, after, limit)

    def session_memory_changes(self, session_id: str, *, include_topics: bool = False) -> dict:
        """汇总单条会话涉及的正式记忆变更与待审项，供会话右侧记忆面板展示与就地编辑。"""
        with self.service.work.read():
            memories = self.service.store.session_memory_changes(session_id)
            pending_items = self.service.queue.for_session(session_id)
            topics = self.service.store.topic_directory() if include_topics else None
        pending = [
            {
                "id": item.id,
                "topic": item.topic,
                "text": item.text,
                "question": item.question,
                "created_at": item.created_at,
                "context": item.context.model_dump(exclude_none=True) if item.context else None,
                "related_ids": list(item.related_ids),
            }
            for item in pending_items
        ]
        result = {
            "session_id": session_id,
            "memories": memories,
            "pending": pending,
            "total": len(memories) + len(pending),
        }
        if topics is not None:
            result["topics"] = topics
        return result

    def read_memory(self, entry_id: str) -> dict:
        entry = self.service.require_entry(entry_id)
        return entry.model_dump(include={"id", "topic", "text", "revision"})

    def memory_detail(self, entry_id: str) -> dict:
        """Documents 详情：补齐上下文、状态、来源、版本历史（memory_versions）与 supersedes 演进链。"""
        with self.service.work.read():
            entry = self.service.require_entry(entry_id, include_deprecated=True)
            versions = self.service.store.memory_history(entry_id)
            chain = self.service.store.evolution_chain(entry_id)
        context = entry.context
        source = (
            {"session_id": entry.source_session_id, "message_id": entry.source_message_id}
            if entry.source_session_id and entry.source_message_id
            else None
        )
        return {
            "id": entry.id,
            "topic": entry.topic,
            "topic_title": entry.topic_title,
            "text": entry.text,
            "revision": entry.revision,
            "status": entry.status,
            "timestamp": entry.timestamp,
            "context": context.model_dump(exclude_none=True) if context else None,
            "supersedes": entry.supersedes,
            "source": source,
            "versions": versions,
            "chain": chain,
        }

    def add_memory(self, topic: str, text: str, request_id: str):
        return self.service.memorize(
            MemoryDraft(topic=topic, text=text), entry_id=f"mem-{request_id}"
        )

    def edit_memory(
        self,
        entry_id: str,
        text: str,
        expected_revision: int,
        topic: str | None = None,
    ):
        patch = {"text": text, "expected_revision": expected_revision}
        if topic is not None:
            patch["topic"] = topic
        return self.service.correct(entry_id, MemoryCorrection(**patch))

    def edit_memory_context(
        self,
        entry_id: str,
        context: MemoryContextPatch | dict | None,
        expected_revision: int,
    ):
        # 只补充或清除上下文时保留原始对话出处：来源属于事实本身，不随补充说明丢失。
        return self.service.correct(
            entry_id,
            MemoryCorrection(context=context, expected_revision=expected_revision),
            preserve_source=True,
        )

    def deprecate_memory(self, entry_id: str, expected_revision: int):
        return self.service.deprecate(entry_id, expected_revision=expected_revision)

    def search_memories(self, query: str, limit: int = 20, topic: str = "") -> dict:
        """按已提交快照做混合检索；支持按主题过滤并用字面子串兜底，弃用事实不出现。"""
        query = query.strip()
        if not query:
            raise ValueError(ErrorMessage.SEARCH_QUERY_CANNOT_BE_EMPTY)
        topic_name = self.service.store.topic_name(topic) if topic.strip() else ""
        snapshot = self.service.store.snapshot()
        entries = snapshot.by_id
        # 主题过滤在检索后执行：候选至少覆盖整个主题，避免大库里主题内命中被全局排名截断；
        # 同时设置上限，避免超大主题一次性拉取过多候选拖慢检索。
        topic_size = (
            sum(1 for record in snapshot.records if record.topic == topic_name) if topic_name else 0
        )
        candidate_limit = min(max(limit * 8, 200, topic_size), 500) if topic_name else limit
        matched: list[tuple[object, float]] = []
        seen: set[str] = set()

        for hit in self.service.retriever.search(query, candidate_limit, snapshot=snapshot):
            record = entries.get(hit.id)
            if record is None or (topic_name and record.topic != topic_name):
                continue
            seen.add(record.id)
            matched.append((record, hit.score))
            if len(matched) >= limit:
                break

        if len(matched) < limit:
            needle = query.lower()
            for record in snapshot.records:
                if record.id in seen or (topic_name and record.topic != topic_name):
                    continue
                if needle in _searchable_text(record):
                    seen.add(record.id)
                    matched.append((record, 0.0))
                    if len(matched) >= limit:
                        break

        links = self.service.store.entry_links({record.id for record, _ in matched})
        hits = []
        for record, score in matched:
            context = record.context
            meta = links.get(record.id, {})
            hits.append(
                {
                    "id": record.id,
                    "topic": record.topic,
                    "text": record.text,
                    "revision": record.revision,
                    "timestamp": record.timestamp,
                    "score": score,
                    "context": context.model_dump(exclude_none=True) if context else None,
                    "supersedes": meta.get("supersedes"),
                    "source": meta.get("source"),
                }
            )
        return {"hits": hits, "mode": self.service.active_retrieval_mode()}

    def inference_sources(self, item_id: str) -> list[dict]:
        with self.service.work.read():
            references = self.service.inferences.source_references(item_id)
            return self.service.store.compare_versions(references)

    # 导入

    def import_documents(
        self,
        documents: Iterable[ImportDocument],
        apply: bool,
        on_progress: Callable[[ImportChunkProgress], None] | None = None,
        extractor=None,
        *,
        total_files: int | None = None,
    ) -> ImportResult:
        if total_files is None:
            if not isinstance(documents, Sized):
                raise ValueError(ErrorMessage.PROVIDE_A_FILE_COUNT_FOR_STREAMED_DOCUMENTS)
            total_files = len(documents)
        if not total_files:
            raise ValueError(
                ErrorMessage.NO_SUPPORTED_FILES_FOUND_FOR_IMPORT_ONLY_THE_CURRENT_DIRECTORY
            )
        total = ImportResult(apply=apply)
        for file_index, document in enumerate(documents, 1):
            file = document.name
            try:
                if document.read_error:
                    raise DocumentError(document.read_error)
                chunks = split_chunks(read_document(Path(file), content=document.content))
            except DocumentError as exc:
                total.errors.append(f"{file}: {exc}")
                total.failed_files += 1
                self._emit(on_progress, file, 0, 0, file_index, total_files, apply, error=str(exc))
                continue
            total.file_chunks.append((file, len(chunks)))
            total.files += 1
            for index, chunk in enumerate(chunks, 1):
                try:
                    result = self.service.import_text(
                        chunk,
                        dry_run=not apply,
                        extractor=extractor,
                    )
                except Exception as exc:  # 单块失败保留已完成写入
                    total.failed_chunks += 1
                    total.errors.append(f"{file}#chunk:{index}: {exc}")
                    self._emit(
                        on_progress,
                        file,
                        index,
                        len(chunks),
                        file_index,
                        total_files,
                        apply,
                        error=(
                            "Check the format, parser dependencies and model settings; "
                            "completed changes are retained."
                        ),
                    )
                    continue
                total.chunks += 1
                total.saved += len(result.admitted)
                total.queued += len(result.queued)
                total.duplicates += len(result.duplicates)
                total.blocked += len(result.blocked)
                self._emit(
                    on_progress,
                    file,
                    index,
                    len(chunks),
                    file_index,
                    total_files,
                    apply,
                    saved=len(result.admitted),
                    queued=len(result.queued),
                    duplicates=len(result.duplicates),
                    blocked=len(result.blocked),
                    admitted=[(entry.topic, entry.text) for entry in result.admitted],
                    pending=[(item.topic, item.text) for item in result.queued],
                )
        return total

    @staticmethod
    def _emit(
        callback: Callable[[ImportChunkProgress], None] | None,
        file: str,
        chunk: int,
        total_chunks: int,
        file_index: int,
        total_files: int,
        apply: bool,
        **kwargs,
    ) -> None:
        if callback is not None:
            callback(
                ImportChunkProgress(
                    file=file,
                    chunk=chunk,
                    total_chunks=total_chunks,
                    file_index=file_index,
                    total_files=total_files,
                    apply=apply,
                    **kwargs,
                )
            )

    # 画像

    def profile(self) -> ProfileSnapshot:
        summary = self.service.profile.profile_summary()
        if summary is None:
            return ProfileSnapshot(body="Run /dream to generate a profile.", status="Not generated")
        return ProfileSnapshot(
            body=summary.text,
            status=f"Last generated {summary.generated_at}"
            if summary.generated_at
            else "Generated profile",
            generated_at=summary.generated_at,
            fact_count=summary.fact_count,
            unique_count=summary.unique_count,
        )

    def export_documents_markdown(
        self,
        scope: Literal["all", "memories", "profile"] = "all",
        topic: str = "",
    ) -> tuple[str, str]:
        """导出画像和/或正式记忆为可读 Markdown，返回 (正文, 建议文件名)。"""
        with self.service.work.read():
            selected_topic = self.service.store.topic_name(topic) if topic.strip() else ""
            profile_text: str | None = None
            profile_generated_at = ""
            if scope in ("all", "profile"):
                summary = self.service.profile.profile_summary()
                if summary is not None:
                    profile_text = summary.text
                    profile_generated_at = summary.generated_at

            topics: list[dict] = []
            entries_by_topic: dict[str, list] = {}
            if scope in ("all", "memories"):
                all_topics = self.service.store.topic_directory()
                if selected_topic:
                    topics = [item for item in all_topics if item["topic"] == selected_topic]
                    entries_by_topic[selected_topic] = list(
                        self.service.store.entries(topic=selected_topic)
                    )
                else:
                    topics = all_topics
                    for entry in self.service.store.entries():
                        entries_by_topic.setdefault(entry.topic, []).append(entry)

        markdown = format_documents_markdown(
            scope=scope,
            profile_text=profile_text,
            profile_generated_at=profile_generated_at,
            topics=topics,
            entries_by_topic=entries_by_topic,
            selected_topic=selected_topic,
        )
        if scope == "profile":
            filename = "syvrio-profile.md"
        elif selected_topic:
            filename = safe_markdown_filename(
                f"syvrio-{selected_topic}", fallback="syvrio-memories"
            )
        elif scope == "memories":
            filename = "syvrio-memories.md"
        else:
            filename = "syvrio-documents.md"
        return markdown, filename
