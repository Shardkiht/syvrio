"""记忆模块的 HTTP 路由：记忆读写、推断来源、待审证据与维护审阅。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import FastAPI, Query
from pydantic import BaseModel, Field, StrictBool, ValidationError

from syvrio.backend.shared.http_contracts import APIError

from ...infra.persistence.work import VaultWork
from ...shared.errors import ErrorCode, ErrorMessage
from .models import ReviewDecision
from .repo.maintenance_review import MaintenanceReviews, ReviewConflict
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


def register_memory_routes(
    app: FastAPI,
    *,
    memory: MemoryUseCases,
    work: VaultWork,
    maintenance_reviews: MaintenanceReviews,
    background: BackgroundMemory,
) -> None:
    """注册记忆与维护审阅端点；由装配方注入记忆域协作者。"""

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

    @app.get("/api/memories/{entry_id}", tags=["web"])
    def read_memory(entry_id: str):
        try:
            return memory.read_memory(entry_id)
        except MemoryTargetError as exc:
            raise APIError(ErrorCode.MEMORY_UNAVAILABLE, str(exc), 404) from exc

    @app.put("/api/memories/{entry_id}", tags=["web"])
    def edit_memory(entry_id: str, body: EditMemoryRequest):
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED, ErrorMessage.CONFIRM_BEFORE_CHANGING_A_MEMORY, 409
            )
        try:
            entry = memory.edit_memory(entry_id, body.text, body.expected_revision)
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
        return {"id": entry.id, "revision": entry.revision}

    @app.get("/api/background/status", tags=["web"])
    def background_status():
        return background.status()

    @app.post("/api/background/distillation/retry", tags=["web"])
    def retry_distillation():
        return background.retry_failed_distillation()

    @app.get("/api/maintenance", tags=["web"])
    def maintenance(after: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50)):
        with work.read():
            return {
                "job": background.maintenance.status(),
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
