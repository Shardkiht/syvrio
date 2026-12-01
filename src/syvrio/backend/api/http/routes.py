"""常驻后端共享的 HTTP 与 SSE 路由。"""

from __future__ import annotations

import asyncio
import errno
import re
import secrets
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import UUID

import anyio
import httpx
from fastapi import FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import ValidationError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.types import Lifespan, Receive, Scope, Send

from syvrio.backend.domain.model.llm import ModelType
from syvrio.backend.domain.model.memory import ReviewDecision
from syvrio.backend.infra.persistence.memory.maintenance_review import ReviewConflict

from ...infra.observability.diagnostics import record_event
from ...infra.persistence.attachment_policy import ATTACHMENT_POLICY, IMAGE_TYPES
from ...infra.persistence.attachments import AttachmentBatch
from ...infra.persistence.documents import DocumentError
from ...infra.persistence.errors import ConversationError
from ...infra.system.gitops import GitError
from ...service.memory.service import MemoryRevisionConflict, MemoryTargetError
from ...shared.errors import ErrorCode, ErrorMessage, UnknownOperationError
from ...updates import service as software_update
from ...updates.installer import UpdateError
from ...utils.command_catalog import parse_command
from .channel import HISTORY_ITEM_LIMIT, APIChannel, APIError
from .http import error_response, guard_hosts
from .models import (
    ActionResponse,
    AddMemoryRequest,
    CancelRequest,
    CancelResponse,
    ChatRequest,
    CommandCatalogResponse,
    CommandRequest,
    CommandResponse,
    ContextUsageResponse,
    CreateSessionResponse,
    EditMemoryRequest,
    HealthResponse,
    HistoryResponse,
    InsertRequest,
    MessageDraft,
    ModelSearchResponse,
    ProviderActionRequest,
    ProviderListResponse,
    SessionDeletionPreview,
    SessionListResponse,
    SwitchSessionHistoryResponse,
    SwitchSessionResponse,
    UpdateCheckResponse,
    UpdateJobResponse,
    UpdateRequest,
)
from .views import ClientViews


@contextmanager
def _download_storage() -> Iterator[None]:
    try:
        yield
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise APIError(
                ErrorCode.DOWNLOAD_STORAGE_FULL, ErrorMessage.INSUFFICIENT_TEMPORARY_STORAGE, 507
            ) from exc
        raise APIError(
            ErrorCode.DOWNLOAD_STORAGE_ERROR,
            ErrorMessage.TEMPORARY_DOWNLOAD_STORAGE_IS_UNAVAILABLE,
            500,
        ) from exc


class AttachmentDownload(FileResponse):
    def __init__(self, directory: tempfile.TemporaryDirectory, **kwargs) -> None:
        self._directory = directory
        super().__init__(Path(directory.name) / "content", **kwargs)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            # 响应结束后就清理快照，因此文件读完前不能把路径交给服务器异步发送。
            if "http.response.pathsend" in scope.get("extensions", {}):
                extensions = dict(scope["extensions"])
                del extensions["http.response.pathsend"]
                scope = {**scope, "extensions": extensions}
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(self._directory.cleanup)


def create_api(
    owner: APIChannel,
    *,
    lifespan: Lifespan[FastAPI] | None = None,
    static_ready: bool = False,
    allowed_hosts: list[str] | None = None,
    host: str = "127.0.0.1",
    resident_token: str | None = None,
) -> FastAPI:
    """对外提供共享协议，服务实例的生命周期由调用方管理。"""
    views = ClientViews(owner)

    def view_key(request: Request) -> str:
        key = request.headers.get("x-syvrio-view", "")
        if key:
            try:
                UUID(key)
            except ValueError as exc:
                raise APIError(
                    ErrorCode.INVALID_VIEW, ErrorMessage.INVALID_CLIENT_VIEW, 422
                ) from exc
        return key

    def channel(request: Request) -> APIChannel:
        return owner.directory.channel(view_key(request))

    app = FastAPI(
        title="Syvrio API",
        version="0.1.0",
        description="Shared API for clients of the local Syvrio backend.",
        lifespan=lifespan,
    )
    instance_id = secrets.token_hex(16)

    guard_hosts(app, host, allowed_hosts)

    @app.exception_handler(APIError)
    async def _api_error(request: Request, exc: APIError):
        return error_response(exc.code, exc.message, exc.status)

    @app.exception_handler(ConversationError)
    async def _conversation_error(request: Request, exc: ConversationError):
        return await _api_error(request, APIError.from_conversation(exc))

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError):
        return error_response(ErrorCode.INVALID_REQUEST, ErrorMessage.INVALID_REQUEST_PAYLOAD, 422)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        return error_response(
            ErrorCode.NOT_FOUND if exc.status_code == 404 else ErrorCode.HTTP_ERROR,
            str(exc.detail),
            exc.status_code,
        )

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        # 避免将异常调用栈或聊天内容泄露给浏览器。
        record_event("web.unhandled", exc)
        return error_response(ErrorCode.INTERNAL_ERROR, ErrorMessage.UNKNOWN_ERROR, 500)

    if resident_token:
        from .update_admission import guard_update_writes

        operations, mcp_writes = owner.local_operations()
        guard_update_writes(app, owner.activity)

        def authenticate(request: Request) -> None:
            supplied = request.headers.get("x-syvrio-token", "")
            if not secrets.compare_digest(supplied.encode(), resident_token.encode()):
                raise APIError(ErrorCode.FORBIDDEN, ErrorMessage.LOCAL_CREDENTIALS_REQUIRED, 403)

        @app.get("/api/resident", include_in_schema=False)
        def resident_info(request: Request):
            authenticate(request)
            return {"protocol": 1, "instance": instance_id}

        @app.post("/api/resident/import-documents", include_in_schema=False)
        async def import_documents(request: Request, apply: bool = False):
            authenticate(request)
            # 收齐并校验整个上传再开始写入，断线不会只执行半个上传目录。
            with tempfile.TemporaryFile() as upload:
                async for chunk in request.stream():
                    await asyncio.to_thread(upload.write, chunk)
                try:
                    return await asyncio.to_thread(operations.import_documents, upload, apply)
                except ValidationError as exc:
                    raise APIError(
                        ErrorCode.INVALID_IMPORT, ErrorMessage.INVALID_DOCUMENT_UPLOAD, 422
                    ) from exc
                except ValueError as exc:
                    raise APIError(ErrorCode.INVALID_IMPORT, str(exc), 422) from exc

        @app.post("/api/resident/{operation}", include_in_schema=False)
        def local_operation(request: Request, operation: str, body: dict):
            authenticate(request)
            if operation in {"update_drain", "update_resume"}:
                ticket = body.get("ticket")
                if not isinstance(ticket, str) or not re.fullmatch(r"[0-9a-f]{32}", ticket):
                    raise APIError(
                        ErrorCode.INVALID_REQUEST, ErrorMessage.INVALID_UPDATE_TICKET, 422
                    )
                if operation == "update_drain":
                    if not owner.activity.reserve(ticket, lambda: owner.directory.busy):
                        raise APIError(
                            ErrorCode.UPDATE_BUSY,
                            ErrorMessage.WAIT_FOR_ACTIVE_WORK_TO_FINISH_BEFORE_UPDATING,
                            409,
                        )
                else:
                    owner.activity.release(ticket)
                return {"ok": True}
            if operation == "shutdown":
                request.app.state.stop_resident()
                return {"stopping": True}
            try:
                if operation == "mcp_write":
                    return mcp_writes.apply(view_key(request), **body)
                return operations.dispatch(operation, body)
            except UnknownOperationError as exc:
                raise APIError(ErrorCode.NOT_FOUND, ErrorMessage.UNKNOWN_OPERATION, 404) from exc
            except KeyError as exc:
                # 操作内部的领域性未命中（如 Inference not found.）透出可读原文，
                # 与「操作名不存在」区分；CLI 远程模式依赖该文案定位问题。
                detail = (
                    exc.args[0]
                    if exc.args and isinstance(exc.args[0], str)
                    else ErrorMessage.UNKNOWN_OPERATION
                )
                raise APIError(ErrorCode.NOT_FOUND, detail, 404) from exc
            except (TypeError, ValueError, GitError) as exc:
                # 参数 ValueError 与 GitError 的 message 可读，TypeError 等技术异常不透出原文。
                message = (
                    "Invalid operation parameters." if isinstance(exc, TypeError) else str(exc)
                )
                raise APIError(ErrorCode.INVALID_OPERATION, message, 422) from exc

    @app.get("/api/health", response_model=HealthResponse, tags=["web"])
    async def health(request: Request):
        return channel(request).health(static_ready=static_ready)

    def update_operation(function, *args):
        try:
            return function(*args)
        except UpdateError as exc:
            record_event("update.failed", exc)
            if exc.stage in {"unmanaged", "busy"}:
                code = (
                    ErrorCode.UPDATE_UNMANAGED
                    if exc.stage == "unmanaged"
                    else ErrorCode.UPDATE_BUSY
                )
                raise APIError(code, str(exc), 409) from exc
            raise APIError(
                ErrorCode.UPDATE_ERROR, ErrorMessage.CHECK_THE_MANAGED_UPDATE_CONFIGURATION, 400
            ) from exc
        except (
            ValueError,
            KeyError,
            TypeError,
            OSError,
            subprocess.SubprocessError,
            httpx.HTTPError,
        ) as exc:
            record_event("update.failed", exc)
            raise APIError(
                ErrorCode.UPDATE_UNAVAILABLE, ErrorMessage.SOFTWARE_UPDATE_SERVICE_UNAVAILABLE, 503
            ) from exc

    @app.get("/api/update", response_model=UpdateCheckResponse, tags=["updates"])
    def check_update(request: Request):
        data = update_operation(software_update.check)
        supplied = request.headers.get("x-syvrio-token", "")
        data["managed"] = (
            data["managed"]
            and bool(resident_token)
            and secrets.compare_digest(supplied.encode(), resident_token.encode())
        )
        return data

    @app.get("/api/update/status", response_model=UpdateJobResponse, tags=["updates"])
    def update_status():
        return update_operation(software_update.status)

    @app.get("/api/update/instance", include_in_schema=False)
    def update_instance():
        return {
            "instance": instance_id,
            "busy": owner.activity.background_busy or owner.directory.busy,
        }

    @app.post("/api/update", status_code=202, response_model=UpdateJobResponse, tags=["updates"])
    def start_update(request: Request, body: UpdateRequest):
        if not resident_token:
            raise APIError(ErrorCode.FORBIDDEN, ErrorMessage.A_MANAGED_RESIDENT_IS_REQUIRED, 403)
        authenticate(request)
        if (
            request.headers.get("content-type", "").partition(";")[0].strip().lower()
            != "application/json"
        ):
            raise APIError(ErrorCode.INVALID_REQUEST, ErrorMessage.SEND_A_JSON_CONFIRMATION, 415)
        if not body.confirmed or not re.fullmatch(r"\d{1,10}\.\d{1,10}\.\d{1,10}", body.version):
            raise APIError(
                ErrorCode.INVALID_UPDATE, ErrorMessage.CONFIRM_A_SPECIFIC_STABLE_RELEASE, 422
            )
        if owner.activity.background_busy or owner.directory.busy:
            raise APIError(
                ErrorCode.UPDATE_BUSY,
                ErrorMessage.WAIT_FOR_ACTIVE_WORK_TO_FINISH_BEFORE_UPDATING,
                409,
            )
        return update_operation(software_update.start, body.version, owner._service.paths)

    @app.get("/api/context-usage", response_model=ContextUsageResponse, tags=["web"])
    async def context_usage(request: Request, session_id: str | None = None):
        return await asyncio.to_thread(channel(request).context_usage, session_id)

    @app.get("/api/inferences/{item_id}/sources", tags=["web"])
    def inference_sources(item_id: str):
        try:
            return {"sources": owner._app_service.memory.inference_sources(item_id)}
        except KeyError as exc:
            raise APIError(ErrorCode.NOT_FOUND, ErrorMessage.INFERENCE_NOT_FOUND, 404) from exc

    @app.get("/api/memories", tags=["web"])
    def memories(
        topic: str = "", q: str = "", after: str = "", limit: int = Query(25, ge=1, le=100)
    ):
        try:
            return owner._app_service.memory.browse_memories(topic, q, after, limit)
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
            entry = owner._app_service.memory.add_memory(body.topic, body.text, body.request_id)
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
            return owner._app_service.memory.read_memory(entry_id)
        except MemoryTargetError as exc:
            raise APIError(ErrorCode.MEMORY_UNAVAILABLE, str(exc), 404) from exc

    @app.put("/api/memories/{entry_id}", tags=["web"])
    def edit_memory(entry_id: str, body: EditMemoryRequest):
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED, ErrorMessage.CONFIRM_BEFORE_CHANGING_A_MEMORY, 409
            )
        try:
            entry = owner._app_service.memory.edit_memory(
                entry_id, body.text, body.expected_revision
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
        return {"id": entry.id, "revision": entry.revision}

    @app.get("/api/maintenance", tags=["web"])
    def maintenance(after: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50)):
        with owner._service.work.read():
            return {
                "job": owner._background.maintenance.status(),
                **owner._service.maintenance_reviews.pending(after, limit),
            }

    @app.get("/api/maintenance/status", tags=["web"])
    def maintenance_status():
        return owner._background.maintenance.status()

    @app.post("/api/maintenance/run", tags=["web"])
    def run_maintenance():
        return owner._background.request_maintenance()

    @app.post("/api/maintenance/{suggestion_id}/review", tags=["web"])
    def review_maintenance(suggestion_id: int, body: ReviewDecision):
        try:
            return owner._service.maintenance_reviews.resolve(suggestion_id, body)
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
            return owner._app_service.memory.pending_evidence(item_id)
        except KeyError as exc:
            raise APIError(
                ErrorCode.NOT_FOUND, ErrorMessage.THIS_CANDIDATE_IS_NO_LONGER_PENDING, 404
            ) from exc

    @app.get("/api/sessions/search", tags=["web"])
    def search_chats(
        q: str = Query(min_length=1, max_length=160), limit: int = Query(20, ge=1, le=50)
    ):
        if not q.strip():
            raise APIError(ErrorCode.INVALID_QUERY, ErrorMessage.ENTER_A_KEYWORD, 422)
        return owner._service.session_query.search_chats(q, limit)

    @app.get("/api/sessions/{session_id}/messages/{message_id}/context", tags=["web"])
    def search_message(session_id: str, message_id: str):
        try:
            return owner._service.session_query.search_message(session_id, message_id)
        except KeyError as exc:
            raise APIError(
                ErrorCode.NOT_FOUND, ErrorMessage.THIS_MESSAGE_IS_NO_LONGER_AVAILABLE, 404
            ) from exc

    @app.get("/api/sessions", response_model=SessionListResponse, tags=["web"])
    async def sessions(
        request: Request,
        limit: int = Query(100, ge=1, le=500),
        archived: bool = False,
        offset: int = Query(0, ge=0),
    ):
        return await asyncio.to_thread(
            channel(request).list_sessions, limit, archived=archived, offset=offset
        )

    @app.post("/api/sessions", response_model=CreateSessionResponse, status_code=201, tags=["web"])
    async def create_session(request: Request):
        return await asyncio.to_thread(views.create_session, view_key(request))

    @app.post("/api/view/disconnect", status_code=204, tags=["web"])
    async def disconnect(request: Request):
        await asyncio.to_thread(owner.directory.disconnect, view_key(request))

    @app.post(
        "/api/sessions/{session_id}/switch",
        response_model=SwitchSessionHistoryResponse | SwitchSessionResponse,
        tags=["web"],
    )
    async def switch_session(
        request: Request,
        session_id: str,
        include_history: bool = False,
        known_version: str | None = Query(None, max_length=128),
    ):
        return await asyncio.to_thread(
            views.switch, view_key(request), session_id, include_history, known_version
        )

    @app.put("/api/sessions/{session_id}/title", status_code=204, tags=["sessions"])
    def rename_session(request: Request, session_id: str, body: dict):
        owner._validate_session_id(session_id)
        owner.directory.rename(view_key(request), session_id, body.get("title"))

    @app.post("/api/sessions/{session_id}/archive", tags=["sessions"])
    async def archive_session(request: Request, session_id: str):
        view_key(request)
        return await asyncio.to_thread(views.archive, session_id, True)

    @app.post("/api/sessions/{session_id}/restore", tags=["sessions"])
    async def restore_session(request: Request, session_id: str):
        view_key(request)
        return await asyncio.to_thread(views.archive, session_id, False)

    @app.get(
        "/api/sessions/{session_id}/deletion-preview",
        response_model=SessionDeletionPreview,
        tags=["web"],
    )
    async def deletion_preview(request: Request, session_id: str):
        return await asyncio.to_thread(owner.deletion_preview, session_id)

    @app.delete("/api/sessions/{session_id}", tags=["web"])
    async def delete_session(
        request: Request,
        session_id: str,
        confirmed: bool = Query(False),
        permanent: bool = Query(False),
        pending_revision: str = Query("", max_length=64),
    ):
        view_key(request)
        if permanent:
            return await asyncio.to_thread(
                owner.delete_session, session_id, confirmed, pending_revision
            )
        return await asyncio.to_thread(views.archive, session_id, True)

    @app.get("/api/sessions/{session_id}", response_model=HistoryResponse, tags=["web"])
    async def history(
        request: Request,
        response: Response,
        session_id: str,
        limit: int = Query(HISTORY_ITEM_LIMIT, ge=1, le=HISTORY_ITEM_LIMIT),
        archived: bool = False,
        include_version: bool = False,
        before_seq: int | None = Query(None, ge=1, le=2**63 - 1),
    ):
        if before_seq is None and include_version and not archived and limit == HISTORY_ITEM_LIMIT:
            version, body = await asyncio.to_thread(
                views.versioned_history, view_key(request), session_id
            )
            response.headers["X-Syvrio-History-Version"] = version
            return body
        return await asyncio.to_thread(
            channel(request).history, session_id, limit, archived=archived, before_seq=before_seq
        )

    @app.get("/api/sessions/{session_id}/tools/{record_id}", tags=["sessions"])
    def tool_result(request: Request, session_id: str, record_id: str, archived: bool = False):
        content = channel(request).tool_result(session_id, record_id, archived=archived)
        return {"content": content}

    @app.get("/api/settings/models", response_model=ModelSearchResponse, tags=["web"])
    async def search_models(
        q: str = Query("", max_length=512),
        refresh: bool = False,
        include_all: bool = False,
        model_type: ModelType | None = None,
    ):
        return await asyncio.to_thread(owner.search_models, q, refresh, include_all, model_type)

    @app.get("/api/settings/providers", response_model=ProviderListResponse, tags=["web"])
    async def providers():
        return await asyncio.to_thread(owner.providers)

    @app.get(
        "/api/sessions/{session_id}/messages/{message_id}/draft",
        response_model=MessageDraft,
        tags=["web"],
    )
    def edit_draft(request: Request, session_id: str, message_id: str):
        return channel(request).edit_draft(session_id, message_id)

    @app.get(
        "/api/sessions/{session_id}/messages/{message_id}/attachments/{attachment_id}", tags=["web"]
    )
    def download_attachment(
        session_id: str,
        message_id: str,
        attachment_id: str,
        archived: bool = False,
        preview: bool = False,
    ):
        owner._validate_session_id(session_id)
        with _download_storage(), ExitStack() as pending:
            directory = tempfile.TemporaryDirectory(prefix="syvrio-download-")
            pending.callback(directory.cleanup)
            with (Path(directory.name) / "content").open("xb") as destination:

                def write_chunk(chunk: bytes) -> None:
                    with _download_storage():
                        destination.write(chunk)

                try:
                    original = owner._sessions.copy_message_attachment(
                        session_id, message_id, attachment_id, write_chunk, archived=archived
                    )
                except KeyError as exc:
                    raise APIError(
                        ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND, 404
                    ) from exc
                except (DocumentError, ValueError, TypeError, OSError) as exc:
                    raise APIError(
                        ErrorCode.ATTACHMENT_UNAVAILABLE,
                        ErrorMessage.RESTORE_THE_MATCHING_ATTACHMENT_ARCHIVE,
                        404,
                    ) from exc
            if original is None:
                raise APIError(
                    ErrorCode.ATTACHMENT_NOT_FOUND,
                    ErrorMessage.ATTACHMENT_NOT_FOUND_IN_THIS_MESSAGE,
                    404,
                )
            item, stat = original
            image_format = IMAGE_TYPES.get(Path(item.filename).suffix)
            inline = (
                preview and image_format is not None and item.media_type == f"image/{image_format}"
            )
            response = AttachmentDownload(
                directory,
                stat_result=stat,
                media_type=item.media_type if inline else "application/octet-stream",
                content_disposition_type="inline" if inline else "attachment",
                filename=item.name,
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
            pending.pop_all()
            return response

    @app.post("/api/settings/providers/{provider}", response_model=ActionResponse, tags=["web"])
    async def provider_action(provider: str, body: ProviderActionRequest):
        return await asyncio.to_thread(owner.provider_action, provider, body)

    @app.get("/api/commands", response_model=CommandCatalogResponse, tags=["web"])
    async def commands():
        return owner.command_catalog()

    @app.post("/api/commands", response_model=CommandResponse, tags=["web"])
    async def run_command(request: Request, body: CommandRequest):
        line = body.line
        if body.pending_text is not None and body.inference_text is not None:
            raise APIError(
                ErrorCode.INVALID_REQUEST, ErrorMessage.SUPPLY_ONLY_ONE_EDITED_TEXT_FIELD, 422
            )
        text = body.pending_text if body.pending_text is not None else body.inference_text
        if text is not None:
            command, action = (
                ("pending", "edit") if body.pending_text is not None else ("inferences", "correct")
            )
            name, argument = parse_command(line)
            parts = argument.split()
            if name != command or len(parts) != 2 or parts[0].lower() != action:
                raise APIError(
                    ErrorCode.INVALID_REQUEST,
                    ErrorMessage.EDITED_TEXT_REQUIRES_ID.format(command, action),
                    422,
                )
            if not text.strip():
                raise APIError(
                    ErrorCode.INVALID_REQUEST, ErrorMessage.EDITED_TEXT_CANNOT_BE_BLANK, 422
                )
            line = f"/{command} {action} {parts[1]} {text}"
        if body.expected_message_id is not None and (
            parse_command(line)[0] != "undo" or not body.session_id
        ):
            raise APIError(
                ErrorCode.INVALID_REQUEST,
                ErrorMessage.A_MESSAGE_TARGET_REQUIRES_UNDO_AND_A_SESSION,
                422,
            )
        if parse_command(line) == ("new", ""):
            return await asyncio.to_thread(views.new_command, view_key(request), body.session_id)
        return await asyncio.to_thread(
            channel(request).execute_command,
            line,
            body.session_id,
            body.confirmed,
            body.expected_message_id,
        )

    @app.post("/api/chat", tags=["web"])
    async def chat(
        request: Request,
        body: ChatRequest,
        replace: str | None = Query(None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$"),
    ):
        return await stream_reply(request, body, replace=replace)

    @app.post("/api/chat/attachments", tags=["web"])
    async def chat_with_files(
        request: Request,
        replace: str | None = Query(None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$"),
    ):
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            raise APIError(
                ErrorCode.INVALID_UPLOAD, ErrorMessage.SEND_FILES_AS_MULTIPART_FORM_DATA, 415
            )

        async def limited_body():
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > ATTACHMENT_POLICY.max_batch_bytes + 512 * 1024:
                    raise APIError(
                        ErrorCode.UPLOAD_TOO_LARGE,
                        ErrorMessage.ATTACHMENT_REQUEST_EXCEEDS_THE_BATCH_LIMIT,
                        413,
                    )
                yield chunk

        try:
            form = await MultiPartParser(
                request.headers,
                limited_body(),
                # 解析器限制原始表单数量，消息的八份名额在内容去重后核算。
                max_fields=3,
            ).parse()
        except MultiPartException as exc:
            raise APIError(
                ErrorCode.INVALID_UPLOAD, ErrorMessage.INVALID_MULTIPART_UPLOAD, 422
            ) from exc
        try:
            message = form.get("message", "")
            session_id = form.get("session_id") or None
            uploads = form.getlist("files")
            if (
                not isinstance(message, str)
                or len(message) > 100_000
                or session_id is not None
                and not isinstance(session_id, str)
                or not all(isinstance(item, UploadFile) for item in uploads)
            ):
                raise APIError(
                    ErrorCode.INVALID_UPLOAD, ErrorMessage.INVALID_ATTACHMENT_OR_MESSAGE, 422
                )
            submission_id = form.get("submission_id")
            if submission_id is not None and (
                not isinstance(submission_id, str)
                or not re.fullmatch(r"[a-f0-9]{32}", submission_id)
            ):
                raise APIError(ErrorCode.INVALID_REQUEST, ErrorMessage.INVALID_SUBMISSION_ID, 422)
            body = ChatRequest(
                message=message.strip() or "Analyze the attached files.",
                session_id=session_id,
                submission_id=submission_id,
            )
            try:
                batch = await asyncio.to_thread(
                    AttachmentBatch.stage,
                    owner._service.paths.attachments_dir,
                    [(item.filename or "", item.file) for item in uploads],
                )
            except DocumentError as exc:
                raise APIError(ErrorCode.INVALID_UPLOAD, str(exc), 422) from exc
        finally:
            await form.close()
        try:
            return await stream_reply(request, body, batch, replace=replace)
        except Exception:
            # 追加日志失败时，与之绑定的一批记录可能已被丢弃。
            if batch.folder.exists():
                batch.discard()
            raise

    async def stream_reply(
        request: Request,
        body: ChatRequest,
        attachments: AttachmentBatch | None = None,
        *,
        replace: str | None = None,
    ):
        if body.submission_id is not None:
            if replace is not None or request.query_params.get("receipt") != "1":
                raise APIError(
                    ErrorCode.INVALID_REQUEST,
                    ErrorMessage.A_SUBMISSION_ID_REQUIRES_A_REGULAR_DELIVERY_RECEIPT,
                    422,
                )
            receipt = await asyncio.to_thread(
                owner.directory.submit_once,
                view_key(request),
                body.submission_id,
                body.message,
                body.session_id,
                attachments,
            )
            return JSONResponse(receipt, status_code=202)
        if replace is None:
            selected, turn = await asyncio.to_thread(
                owner.directory.submit,
                view_key(request),
                body.message,
                body.session_id,
                attachments,
            )
        else:
            selected = channel(request)
            edit_id = request.headers.get("x-syvrio-edit")
            if edit_id is not None and not re.fullmatch(r"[a-f0-9]{32}", edit_id):
                raise APIError(
                    ErrorCode.INVALID_REQUEST, ErrorMessage.INVALID_EDIT_RECEIPT_IDENTIFIER, 422
                )
            # 页面重载会获得新的导航视图。凭已保存的编辑令牌、会话、目标和请求内容，
            # 仍能取回原来的回执。
            receipt_owner = f"edit:{edit_id}" if edit_id else view_key(request)
            turn = await asyncio.to_thread(
                selected.scheduling.replace,
                receipt_owner,
                replace,
                body.message,
                body.session_id,
                attachments,
            )
        if request.query_params.get("receipt") == "1":
            return JSONResponse(turn.receipt(), status_code=202)
        return StreamingResponse(
            selected.stream(turn),
            media_type="text/event-stream; charset=utf-8",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/chat/queue", tags=["chat"])
    def queue_state(request: Request):
        return owner.directory.queue_state(view_key(request))

    @app.delete("/api/chat/queue/{turn_id}", status_code=204, tags=["chat"])
    def remove_queued(request: Request, turn_id: int):
        channel(request).scheduling.remove_queued(turn_id)

    @app.get("/api/chat/turns/{turn_id}", tags=["chat"])
    async def replay(request: Request, turn_id: int, after: int = Query(0, ge=0)):
        selected = channel(request)
        turn = selected.scheduling.registry.get(turn_id, selected._conversation.current_id)
        if turn is None:
            raise APIError(
                ErrorCode.TURN_NOT_FOUND,
                ErrorMessage.THIS_TURN_IS_UNAVAILABLE_RELOAD_SESSION_HISTORY,
                404,
            )
        return StreamingResponse(
            selected.stream(turn, after),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/chat/insert", status_code=204, tags=["web"])
    async def insert(request: Request, body: InsertRequest):
        await asyncio.to_thread(
            channel(request).scheduling.insert, body.turn_id, body.session_id, body.message
        )

    @app.post("/api/chat/cancel", response_model=CancelResponse, tags=["web"])
    async def cancel(request: Request, body: CancelRequest):
        selected = channel(request)
        cancelled = selected.cancel(body.turn_id)
        return CancelResponse(
            cancelled=cancelled,
            turn_id=body.turn_id,
            active_turn_id=selected.active_turn_id(),
        )

    return app
