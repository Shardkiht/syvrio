"""会话模块的 HTTP 路由：会话列表、历史读取、归档删除、草稿与附件下载。"""

from __future__ import annotations

import asyncio
import errno
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import anyio
from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.types import Receive, Scope, Send

from syvrio.backend.infra.base.errors import ErrorCode, ErrorMessage
from syvrio.backend.infra.base.http_contracts import HISTORY_ITEM_LIMIT, APIError, view_key

from ...infra.persistence.attachment_policy import IMAGE_TYPES
from ...infra.persistence.documents import DocumentError
from .export import format_session_markdown, markdown_download_headers, safe_markdown_filename

if TYPE_CHECKING:
    from .protocols import SessionGateway, SessionRouteChannel, SessionRouteHost, SessionViews
    from .repo.query import SessionQuery


class SessionInfo(BaseModel):
    id: str
    title: str
    title_pending: bool = False
    messages: int = 0
    started_at: str = ""
    updated_at: str = ""
    last_message_at: str = ""
    pinned_at: str = ""
    current: bool = False


class SessionListResponse(BaseModel):
    items: list[SessionInfo]
    has_more: bool = False


class CreateSessionResponse(BaseModel):
    """新对话在发送第一条消息前，session_id 始终为空。"""

    session_id: str | None = None
    title: str = ""
    draft: bool = True


class SwitchSessionResponse(BaseModel):
    session_id: str
    title: str


class DeleteSessionResponse(BaseModel):
    session_id: str
    deleted: bool = True


class PendingDeletionItem(BaseModel):
    id: str
    text: str


class SessionDeletionPreview(BaseModel):
    pending: list[PendingDeletionItem]
    revision: str


class ToolCallInfo(BaseModel):
    id: str = ""
    name: str
    arguments: dict | None = None


class ReasoningBlock(BaseModel):
    text: str = ""
    seconds: float | None = None


class HistoryItem(BaseModel):
    id: str = ""
    role: Literal["user", "assistant", "tool", "summary", "error"]
    content: str = ""
    attachments: list[dict[str, str | int]] = Field(default_factory=list)
    at: str = ""
    reasoning: ReasoningBlock | None = None
    tool_calls: list[ToolCallInfo] = Field(default_factory=list)
    tool_name: str | None = None
    tool_call_id: str | None = None
    tool_content_length: int | None = None
    tool_content_truncated: bool = False
    tool_ok: bool | None = None
    interrupted: bool = False
    code: str = ""
    turn_root: str = ""
    attempt_id: str = ""
    attempt_index: int | None = None
    attempt_active_index: int | None = None
    attempt_count: int | None = None
    attempt_ids: list[str] = Field(default_factory=list)


class TurnAttemptResponse(BaseModel):
    session_id: str
    turn_root: str
    attempt_id: str
    attempt_index: int
    attempt_active_index: int
    attempt_count: int
    attempt_ids: list[str]
    items: list[HistoryItem]
    history_version: str = ""
    queue_revision: int | None = None


class SelectAttemptRequest(BaseModel):
    attempt_id: str = Field(min_length=1, max_length=128)


class DraftAttachment(BaseModel):
    message_id: str
    id: str
    name: str
    media_type: str


class MessageDraft(BaseModel):
    text: str
    attachments: list[DraftAttachment]


class HistoryResponse(BaseModel):
    session_id: str
    title: str
    items: list[HistoryItem]
    summary: str | None = None
    has_earlier: bool = False
    earlier_cursor: int | None = None
    current: bool = False


class SwitchSessionHistoryResponse(SwitchSessionResponse):
    history_version: str
    history: HistoryResponse | None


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


def register_sessions_routes(
    app: FastAPI,
    *,
    host: SessionRouteHost,
    views: SessionViews,
    session_query: SessionQuery,
    sessions: SessionGateway,
) -> None:
    """注册会话端点；由装配方注入会话查询、存储、视图与宿主目录。"""

    def channel(request: Request) -> SessionRouteChannel:
        return host.directory.channel(view_key(request))

    @app.get("/api/sessions/search", tags=["web"])
    def search_chats(
        q: str = Query(min_length=1, max_length=160), limit: int = Query(20, ge=1, le=50)
    ):
        if not q.strip():
            raise APIError(ErrorCode.INVALID_QUERY, ErrorMessage.ENTER_A_KEYWORD, 422)
        return session_query.search_chats(q, limit)

    @app.get("/api/sessions/{session_id}/messages/{message_id}/context", tags=["web"])
    def search_message(session_id: str, message_id: str, include_archived: bool = False):
        try:
            return session_query.search_message(
                session_id, message_id, include_archived=include_archived
            )
        except KeyError as exc:
            raise APIError(
                ErrorCode.NOT_FOUND, ErrorMessage.THIS_MESSAGE_IS_NO_LONGER_AVAILABLE, 404
            ) from exc

    @app.get("/api/sessions", response_model=SessionListResponse, tags=["web"])
    async def list_sessions(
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
        await asyncio.to_thread(host.directory.disconnect, view_key(request))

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
        host.validate_session_id(session_id)
        host.directory.rename(view_key(request), session_id, body.get("title"))

    @app.post("/api/sessions/{session_id}/archive", tags=["sessions"])
    async def archive_session(request: Request, session_id: str):
        view_key(request)
        return await asyncio.to_thread(views.archive, session_id, True)

    @app.post("/api/sessions/{session_id}/restore", tags=["sessions"])
    async def restore_session(request: Request, session_id: str):
        view_key(request)
        return await asyncio.to_thread(views.archive, session_id, False)

    @app.post("/api/sessions/{session_id}/pin", tags=["sessions"])
    async def pin_session(request: Request, session_id: str):
        view_key(request)
        return await asyncio.to_thread(views.pin, session_id, True)

    @app.post("/api/sessions/{session_id}/unpin", tags=["sessions"])
    async def unpin_session(request: Request, session_id: str):
        view_key(request)
        return await asyncio.to_thread(views.pin, session_id, False)

    @app.get(
        "/api/sessions/{session_id}/deletion-preview",
        response_model=SessionDeletionPreview,
        tags=["web"],
    )
    async def deletion_preview(request: Request, session_id: str):
        return await asyncio.to_thread(host.deletion_preview, session_id)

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
                host.delete_session, session_id, confirmed, pending_revision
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

    @app.get("/api/sessions/{session_id}/export.md", tags=["web"])
    def export_session_markdown(session_id: str, archived: bool = False):
        host.validate_session_id(session_id)
        try:
            data = sessions.export_session(session_id, archived=archived)
        except KeyError as exc:
            raise APIError(
                ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND, 404
            ) from exc
        markdown = format_session_markdown(
            data["title"],
            session_id=data["session_id"],
            started_at=data["started_at"],
            updated_at=data["updated_at"],
            summary=data["summary"],
            items=data["items"],
        )
        filename = safe_markdown_filename(data["title"], fallback=session_id)
        return Response(
            content=markdown,
            media_type="text/markdown; charset=utf-8",
            headers=markdown_download_headers(filename),
        )

    @app.get("/api/sessions/{session_id}/tools/{record_id}", tags=["sessions"])
    def tool_result(request: Request, session_id: str, record_id: str, archived: bool = False):
        content = channel(request).tool_result(session_id, record_id, archived=archived)
        return {"content": content}

    @app.get(
        "/api/sessions/{session_id}/turns/{turn_root}/attempts/{attempt_id}",
        response_model=TurnAttemptResponse,
        tags=["web"],
    )
    async def read_turn_attempt(
        request: Request,
        session_id: str,
        turn_root: str,
        attempt_id: str,
        archived: bool = False,
    ):
        return await asyncio.to_thread(
            channel(request).read_turn_attempt,
            session_id,
            turn_root,
            attempt_id,
            archived=archived,
        )

    @app.post(
        "/api/sessions/{session_id}/turns/{turn_root}/attempt",
        response_model=TurnAttemptResponse,
        tags=["web"],
    )
    async def select_turn_attempt(
        request: Request,
        session_id: str,
        turn_root: str,
        body: SelectAttemptRequest,
    ):
        return await asyncio.to_thread(
            channel(request).select_turn_attempt,
            session_id,
            turn_root,
            body.attempt_id,
        )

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
        host.validate_session_id(session_id)
        with _download_storage(), ExitStack() as pending:
            directory = tempfile.TemporaryDirectory(prefix="syvrio-download-")
            pending.callback(directory.cleanup)
            with (Path(directory.name) / "content").open("xb") as destination:

                def write_chunk(chunk: bytes) -> None:
                    with _download_storage():
                        destination.write(chunk)

                try:
                    original = sessions.copy_message_attachment(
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
