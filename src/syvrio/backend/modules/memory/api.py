"""记忆模块的 HTTP 路由：记忆读写、推断来源、待审证据与维护审阅。"""

from __future__ import annotations

from threading import Lock
from typing import TYPE_CHECKING, Literal

from fastapi import FastAPI, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from syvrio.backend.infra.base.errors import ErrorCode, ErrorMessage
from syvrio.backend.infra.base.http_contracts import APIError
from syvrio.backend.infra.base.tokens import estimate_tokens
from syvrio.backend.modules.sessions import SESSION_ID_RE, markdown_download_headers

from ...infra.config import ConfigError
from ...infra.persistence.work import VaultWork
from .models import MemoryContextPatch, ReviewDecision
from .repo.maintenance_review import MaintenanceReviews, ReviewConflict
from .repo.soul import (
    DEFAULT_PERSONA,
    SOUL_MAX_TOKENS,
    read_soul_document,
    save_soul_document,
)
from .service.core import MemoryRevisionConflict, MemoryTargetError

if TYPE_CHECKING:
    from .background import BackgroundMemory
    from .service.usecases import MemoryUseCases


class ManualMemoryRequest(BaseModel):
    text: str = Field(min_length=1)
    confirmed: StrictBool


class AddMemoryRequest(ManualMemoryRequest):
    topic: str = Field(min_length=1)
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class EditMemoryRequest(ManualMemoryRequest):
    expected_revision: int = Field(ge=1)
    topic: str | None = Field(default=None, min_length=1)


class EditMemoryContextRequest(BaseModel):
    """上下文按补丁合并：省略的字段保持原值，显式 null 才清除；整体 null 清空上下文。"""

    context: MemoryContextPatch | None
    expected_revision: int = Field(ge=1)
    confirmed: StrictBool


class DeprecateMemoryRequest(BaseModel):
    expected_revision: int = Field(ge=1)
    confirmed: StrictBool


class UpdateTopicRequest(BaseModel):
    topic: str = Field(min_length=1)
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    category: str | None = Field(default=None, max_length=120)
    confirmed: StrictBool


class MergeTopicRequest(BaseModel):
    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    confirmed: StrictBool


class ResolveReviewRequest(BaseModel):
    action: Literal["approve", "reject", "edit"]
    text: str | None = None
    confirmed: StrictBool


class BackgroundScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool | None = None
    interval_hours: float | None = Field(default=None, gt=0, le=87600)
    next_at: float | None = Field(default=None, gt=0, le=4_102_444_800)


class SoulDocument(BaseModel):
    text: str
    exists: bool
    default_text: str
    tokens: int
    max_tokens: int
    truncated: bool


class SaveSoulRequest(BaseModel):
    text: str = Field(max_length=200_000)
    confirmed: StrictBool


def _build_soul_document(text: str, exists: bool) -> SoulDocument:
    tokens = estimate_tokens(text.strip()) if text.strip() else 0
    return SoulDocument(
        text=text,
        exists=exists,
        default_text=DEFAULT_PERSONA,
        tokens=tokens,
        max_tokens=SOUL_MAX_TOKENS,
        truncated=tokens > SOUL_MAX_TOKENS,
    )


def register_memory_routes(
    app: FastAPI,
    *,
    memory: MemoryUseCases,
    work: VaultWork,
    maintenance_reviews: MaintenanceReviews,
    background: BackgroundMemory,
) -> None:
    """注册记忆与维护审阅端点；由装配方注入记忆域协作者。"""

    @app.get("/api/documents/counts", tags=["web"])
    def document_counts():
        with work.read():
            confirmed = memory.inference_count("confirmed")
            deprecated = memory.inference_count("deprecated")
        return {
            "confirmed_inferences": confirmed,
            "deprecated_inferences": deprecated,
            "inferences": confirmed + deprecated,
        }

    @app.get("/api/documents/export.md", tags=["web"])
    def export_documents_markdown(
        scope: Literal["all", "memories", "profile"] = "all",
        topic: str = "",
    ):
        try:
            markdown, filename = memory.export_documents_markdown(scope=scope, topic=topic)
        except ValueError as exc:
            raise APIError(
                ErrorCode.INVALID_TOPIC, ErrorMessage.INVALID_OR_AMBIGUOUS_TOPIC, 422
            ) from exc
        return Response(
            content=markdown,
            media_type="text/markdown; charset=utf-8",
            headers=markdown_download_headers(filename),
        )

    @app.get("/api/inbox/counts", tags=["web"])
    def inbox_counts():
        with work.read():
            facts = memory.pending_count()
            inferences = memory.inference_count("hypothesis")
            suggestions = maintenance_reviews.pending_count()
        return {
            "facts": facts,
            "inferences": inferences,
            "suggestions": suggestions,
            "total": facts + inferences + suggestions,
        }

    @app.get("/api/pending", tags=["web"])
    def browse_pending(
        q: str = "",
        after: int = Query(0, ge=0),
        limit: int = Query(30, ge=1, le=100),
        topic: str = "",
    ):
        return memory.browse_pending(q, after, limit, topic=topic)

    @app.post("/api/pending/{item_id}/resolve", tags=["web"])
    def resolve_pending(item_id: str, body: ResolveReviewRequest):
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED, ErrorMessage.CONFIRM_BEFORE_ADDING_A_MEMORY, 409
            )
        if memory.service.queue.get(item_id, active_only=True) is None:
            raise APIError(
                ErrorCode.NOT_FOUND, ErrorMessage.THIS_CANDIDATE_IS_NO_LONGER_PENDING, 404
            )
        try:
            if body.action == "reject":
                memory.reject(item_id)
            elif body.action == "edit":
                if not body.text or not body.text.strip():
                    raise ValueError(ErrorMessage.EDITED_TEXT_CANNOT_BE_BLANK)
                memory.approve(item_id, text_override=body.text.strip())
            else:
                memory.approve(item_id)
        except KeyError as exc:
            raise APIError(
                ErrorCode.NOT_FOUND, ErrorMessage.THIS_CANDIDATE_IS_NO_LONGER_PENDING, 404
            ) from exc
        except ValueError as exc:
            raise APIError(ErrorCode.INVALID_MEMORY, str(exc), 422) from exc
        return {"status": "ok", "id": item_id, "pending_count": memory.pending_count()}

    @app.get("/api/inferences", tags=["web"])
    def browse_inferences(
        status: Literal["", "hypothesis", "confirmed", "deprecated"] = "",
        q: str = "",
        after: str = "",
        limit: int = Query(30, ge=1, le=100),
        topic: str = "",
    ):
        return memory.browse_inferences(status, q, after, limit, topic=topic)

    @app.post("/api/inferences/{item_id}/resolve", tags=["web"])
    def resolve_inference(item_id: str, body: ResolveReviewRequest):
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED, ErrorMessage.CONFIRM_BEFORE_ADDING_A_MEMORY, 409
            )
        verb = {"approve": "confirm", "reject": "reject", "edit": "correct"}[body.action]
        try:
            if body.action == "edit" and (not body.text or not body.text.strip()):
                raise ValueError(ErrorMessage.EDITED_TEXT_CANNOT_BE_BLANK)
            updated = memory.resolve_inference(
                item_id, verb, body.text.strip() if body.text else None
            )
        except KeyError as exc:
            raise APIError(ErrorCode.NOT_FOUND, ErrorMessage.INFERENCE_NOT_FOUND, 404) from exc
        except ValueError as exc:
            raise APIError(ErrorCode.INVALID_MEMORY, str(exc), 422) from exc
        return {"status": "ok", "id": updated.id, "status_after": updated.status}

    @app.get("/api/inferences/{item_id}/sources", tags=["web"])
    def inference_sources(item_id: str):
        try:
            return {"sources": memory.inference_sources(item_id)}
        except KeyError as exc:
            raise APIError(ErrorCode.NOT_FOUND, ErrorMessage.INFERENCE_NOT_FOUND, 404) from exc

    @app.get("/api/memories", tags=["web"])
    def memories(
        topic: str = "", q: str = "", after: str = "", limit: int = Query(25, ge=1, le=100)
    ):
        try:
            return memory.browse_memories(topic, q, after, limit)
        except ValueError as exc:
            raise APIError(
                ErrorCode.INVALID_TOPIC, ErrorMessage.INVALID_OR_AMBIGUOUS_TOPIC, 422
            ) from exc

    @app.post("/api/memories", tags=["web"])
    def create_memory(body: AddMemoryRequest):
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED, ErrorMessage.CONFIRM_BEFORE_ADDING_A_MEMORY, 409
            )
        try:
            entry = memory.add_memory(body.topic, body.text, body.request_id)
        except ValidationError as exc:
            raise APIError(
                ErrorCode.INVALID_MEMORY, ErrorMessage.CHECK_THE_MEMORY_TEXT_AND_TOPIC, 422
            ) from exc
        except ValueError as exc:
            raise APIError(ErrorCode.INVALID_MEMORY, str(exc), 422) from exc
        return {"id": entry.id, "revision": entry.revision}

    @app.get("/api/memories/search", tags=["web"])
    def search_memories(
        q: str = Query("", max_length=500),
        topic: str = "",
        limit: int = Query(20, ge=1, le=100),
    ):
        # 语义检索走混合检索器；必须注册在 /api/memories/{entry_id} 之前，否则会被路径参数吞掉。
        try:
            return memory.search_memories(q, limit, topic=topic)
        except ValueError as exc:
            code = ErrorCode.INVALID_QUERY if not q.strip() else ErrorCode.INVALID_TOPIC
            raise APIError(code, str(exc), 422) from exc

    @app.get("/api/memories/session", tags=["web"])
    def session_memories(
        session_id: str = Query(min_length=1),
        include_topics: bool = False,
    ):
        # 归入 /api/memories 命名空间且注册在 /api/memories/{entry_id} 之前，避免被路径参数吞掉。
        if not SESSION_ID_RE.fullmatch(session_id):
            raise APIError(ErrorCode.INVALID_SESSION_ID, ErrorMessage.INVALID_SESSION_ID, 422)
        return memory.session_memory_changes(session_id, include_topics=include_topics)

    @app.get("/api/memories/{entry_id}", tags=["web"])
    def read_memory(entry_id: str):
        try:
            return memory.read_memory(entry_id)
        except MemoryTargetError as exc:
            raise APIError(ErrorCode.MEMORY_UNAVAILABLE, str(exc), 404) from exc

    @app.get("/api/memories/{entry_id}/detail", tags=["web"])
    def memory_detail(entry_id: str):
        try:
            return memory.memory_detail(entry_id)
        except MemoryTargetError as exc:
            raise APIError(ErrorCode.MEMORY_UNAVAILABLE, str(exc), 404) from exc

    @app.put("/api/memories/{entry_id}/context", tags=["web"])
    def edit_memory_context(entry_id: str, body: EditMemoryContextRequest):
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED, ErrorMessage.CONFIRM_BEFORE_CHANGING_A_MEMORY, 409
            )
        try:
            entry = memory.edit_memory_context(entry_id, body.context, body.expected_revision)
        except MemoryRevisionConflict as exc:
            raise APIError(ErrorCode.MEMORY_CHANGED, str(exc), 409) from exc
        except MemoryTargetError as exc:
            raise APIError(ErrorCode.MEMORY_UNAVAILABLE, str(exc), 404) from exc
        except ValidationError as exc:
            raise APIError(
                ErrorCode.INVALID_MEMORY, ErrorMessage.CHECK_THE_MEMORY_CONTEXT, 422
            ) from exc
        except ValueError as exc:
            raise APIError(ErrorCode.INVALID_MEMORY, str(exc), 422) from exc
        return {
            "id": entry.id,
            "revision": entry.revision,
            "context": entry.context.model_dump(exclude_none=True) if entry.context else None,
        }

    @app.post("/api/memories/{entry_id}/deprecate", tags=["web"])
    def deprecate_memory(entry_id: str, body: DeprecateMemoryRequest):
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED,
                ErrorMessage.CONFIRM_BEFORE_DEPRECATING_A_MEMORY,
                409,
            )
        try:
            entry = memory.deprecate_memory(entry_id, body.expected_revision)
        except MemoryRevisionConflict as exc:
            raise APIError(ErrorCode.MEMORY_CHANGED, str(exc), 409) from exc
        except MemoryTargetError as exc:
            raise APIError(ErrorCode.MEMORY_UNAVAILABLE, str(exc), 404) from exc
        except ValueError as exc:
            raise APIError(ErrorCode.INVALID_MEMORY, str(exc), 422) from exc
        return {"id": entry.id, "revision": entry.revision, "status": entry.status}

    @app.put("/api/memories/{entry_id}", tags=["web"])
    def edit_memory(entry_id: str, body: EditMemoryRequest):
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED, ErrorMessage.CONFIRM_BEFORE_CHANGING_A_MEMORY, 409
            )
        try:
            entry = memory.edit_memory(
                entry_id, body.text, body.expected_revision, topic=body.topic
            )
        except MemoryRevisionConflict as exc:
            raise APIError(ErrorCode.MEMORY_CHANGED, str(exc), 409) from exc
        except MemoryTargetError as exc:
            raise APIError(ErrorCode.MEMORY_UNAVAILABLE, str(exc), 404) from exc
        except ValidationError as exc:
            raise APIError(
                ErrorCode.INVALID_MEMORY, ErrorMessage.CHECK_THE_MEMORY_TEXT, 422
            ) from exc
        except ValueError as exc:
            raise APIError(ErrorCode.INVALID_MEMORY, str(exc), 422) from exc
        return {"id": entry.id, "revision": entry.revision, "topic": entry.topic}

    @app.get("/api/topics", tags=["web"])
    def list_topics():
        return {"topics": memory.topic_directory()}

    @app.put("/api/topics", tags=["web"])
    def update_topic(body: UpdateTopicRequest):
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED, ErrorMessage.CONFIRM_BEFORE_CHANGING_A_TOPIC, 409
            )
        try:
            return memory.update_topic(
                body.topic,
                title=body.title,
                description=body.description,
                category=body.category,
            )
        except KeyError as exc:
            raise APIError(ErrorCode.NOT_FOUND, ErrorMessage.TOPIC_NOT_FOUND, 404) from exc
        except ValueError as exc:
            raise APIError(ErrorCode.INVALID_TOPIC, str(exc), 422) from exc

    @app.post("/api/topics/merge", tags=["web"])
    def merge_topic(body: MergeTopicRequest):
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED, ErrorMessage.CONFIRM_BEFORE_MERGING_TOPICS, 409
            )
        try:
            return memory.merge_topic(body.source, body.target)
        except KeyError as exc:
            raise APIError(ErrorCode.NOT_FOUND, ErrorMessage.TOPIC_NOT_FOUND, 404) from exc
        except ValueError as exc:
            raise APIError(ErrorCode.INVALID_TOPIC, str(exc), 422) from exc

    @app.get("/api/background/status", tags=["web"])
    def background_status():
        return background.status()

    @app.put("/api/background/{task}/schedule", tags=["web"])
    def update_background_schedule(
        task: Literal["dream", "maintenance", "distillation"],
        body: BackgroundScheduleRequest,
    ):
        try:
            return background.update_schedule(
                task,
                enabled=body.enabled,
                interval_hours=body.interval_hours,
                next_at=body.next_at,
            )
        except ConfigError as exc:
            raise APIError(ErrorCode.INVALID_REQUEST, str(exc), 422) from exc

    @app.post("/api/background/distillation/retry", tags=["web"])
    def retry_distillation():
        return background.retry_failed_distillation()

    @app.get("/api/maintenance", tags=["web"])
    def maintenance(after: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50)):
        with work.read():
            return {
                "job": background.maintenance.status(),
                "total": maintenance_reviews.pending_count(),
                **maintenance_reviews.pending(after, limit),
            }

    @app.get("/api/maintenance/status", tags=["web"])
    def maintenance_status():
        return background.maintenance.status()

    @app.post("/api/maintenance/run", tags=["web"])
    def run_maintenance():
        return background.request_maintenance()

    @app.post("/api/maintenance/{suggestion_id}/review", tags=["web"])
    def review_maintenance(suggestion_id: int, body: ReviewDecision):
        try:
            return maintenance_reviews.resolve(suggestion_id, body)
        except KeyError as exc:
            raise APIError(
                ErrorCode.NOT_FOUND, ErrorMessage.MAINTENANCE_SUGGESTION_NOT_FOUND, 404
            ) from exc
        except ReviewConflict as exc:
            raise APIError(ErrorCode.MAINTENANCE_CHANGED, str(exc), 409) from exc
        except ValueError as exc:
            raise APIError(ErrorCode.INVALID_DECISION, str(exc), 422) from exc

    @app.get("/api/pending/{item_id}/evidence", tags=["web"])
    def pending_evidence(item_id: str):
        try:
            return memory.pending_evidence(item_id)
        except KeyError as exc:
            raise APIError(
                ErrorCode.NOT_FOUND, ErrorMessage.THIS_CANDIDATE_IS_NO_LONGER_PENDING, 404
            ) from exc

    soul_lock = Lock()
    soul_paths = memory.service.paths

    @app.get("/api/soul", response_model=SoulDocument, tags=["web"])
    def read_soul() -> SoulDocument:
        with soul_lock:
            try:
                text, exists = read_soul_document(soul_paths)
            except ValueError as exc:
                raise APIError(ErrorCode.INVALID_REQUEST, str(exc), 422) from exc
        return _build_soul_document(text, exists)

    @app.put("/api/soul", response_model=SoulDocument, tags=["web"])
    def write_soul(body: SaveSoulRequest) -> SoulDocument:
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED, ErrorMessage.CONFIRM_BEFORE_SAVING_SOUL, 409
            )
        with soul_lock:
            try:
                saved = save_soul_document(soul_paths, body.text)
            except ValueError as exc:
                raise APIError(ErrorCode.INVALID_REQUEST, str(exc), 422) from exc
        return _build_soul_document(saved, True)
