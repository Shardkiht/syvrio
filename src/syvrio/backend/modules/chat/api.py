"""对话智能体模块的 HTTP 路由：流式对话、附件上传、回合排队、插入与取消。"""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING

from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from syvrio.backend.infra.base.errors import ErrorCode, ErrorMessage
from syvrio.backend.infra.base.http_contracts import APIError, view_key
from syvrio.backend.infra.base.paths import SyvrioPaths

from ...infra.persistence.attachment_policy import ATTACHMENT_POLICY
from ...infra.persistence.attachments import AttachmentBatch
from ...infra.persistence.documents import DocumentError

if TYPE_CHECKING:
    from .protocols import AgentRouteChannel, AgentRouteDirectory


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
    session_id: str | None = None
    submission_id: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")


class AttachmentChatRequest(ChatRequest):
    message: str = Field(max_length=100_000)


class BatchChatItem(BaseModel):
    message: str = Field(default="", max_length=100_000)
    submission_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    file_count: int = Field(default=0, ge=0, le=ATTACHMENT_POLICY.max_files)


class BatchChatRequest(BaseModel):
    session_id: str | None = None
    items: list[BatchChatItem] = Field(min_length=1, max_length=50)


class InsertRequest(ChatRequest):
    turn_id: int


class QueuedEditRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)


class CancelRequest(BaseModel):
    turn_id: int


class CancelResponse(BaseModel):
    cancelled: bool
    turn_id: int
    active_turn_id: int | None = None


class RetryRequest(BaseModel):
    session_id: str
    message_id: str


_JSON_BATCH_MAX_BYTES = 2 * 1024 * 1024


def register_agent_routes(
    app: FastAPI,
    *,
    directory: AgentRouteDirectory,
    paths: SyvrioPaths,
) -> None:
    """注册对话与回合调度端点；由装配方注入会话目录、附件目录与 Runtime 缓存。"""

    def channel(request: Request) -> AgentRouteChannel:
        return directory.channel(view_key(request))

    @app.post("/api/chat", tags=["web"])
    async def chat(
        request: Request,
        body: ChatRequest,
        replace: str | None = Query(None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$"),
    ):
        return await stream_reply(request, body, replace=replace)

    @app.post("/api/chat/batch", tags=["web"])
    async def chat_batch(request: Request):
        content_type = request.headers.get("content-type", "").lower()
        staged_batches: list[AttachmentBatch] = []
        if content_type.startswith("multipart/form-data"):
            max_total = ATTACHMENT_POLICY.max_batch_bytes * 10 + 512 * 1024

            async def limited_batch_body():
                size = 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > max_total:
                        raise APIError(
                            ErrorCode.UPLOAD_TOO_LARGE,
                            ErrorMessage.ATTACHMENT_REQUEST_EXCEEDS_THE_BATCH_LIMIT,
                            413,
                        )
                    yield chunk

            try:
                form = await MultiPartParser(
                    request.headers,
                    limited_batch_body(),
                    max_fields=2,
                    max_files=ATTACHMENT_POLICY.max_files * 10,
                ).parse()
            except MultiPartException as exc:
                raise APIError(
                    ErrorCode.INVALID_UPLOAD, ErrorMessage.INVALID_MULTIPART_UPLOAD, 422
                ) from exc
            try:
                raw_payload = form.get("payload")
                uploads = form.getlist("files")
                if not isinstance(raw_payload, str) or not all(
                    isinstance(item, UploadFile) for item in uploads
                ):
                    raise APIError(
                        ErrorCode.INVALID_UPLOAD, ErrorMessage.INVALID_ATTACHMENT_OR_MESSAGE, 422
                    )
                try:
                    body = BatchChatRequest.model_validate_json(raw_payload)
                except ValidationError as exc:
                    raise APIError(
                        ErrorCode.INVALID_REQUEST, ErrorMessage.INVALID_ATTACHMENT_OR_MESSAGE, 422
                    ) from exc
                expected_files = sum(item.file_count for item in body.items)
                if expected_files != len(uploads):
                    raise APIError(
                        ErrorCode.INVALID_UPLOAD, ErrorMessage.INVALID_ATTACHMENT_OR_MESSAGE, 422
                    )
                cursor = 0
                entries: list[tuple[str, str, AttachmentBatch | None]] = []
                try:
                    for item in body.items:
                        batch: AttachmentBatch | None = None
                        if item.file_count:
                            slice_files = uploads[cursor : cursor + item.file_count]
                            cursor += item.file_count
                            batch = await asyncio.to_thread(
                                AttachmentBatch.stage,
                                paths.attachments_dir,
                                [(up.filename or "", up.file) for up in slice_files],
                            )
                            staged_batches.append(batch)
                            await asyncio.to_thread(batch.parse_documents, paths)
                        entries.append((item.submission_id, item.message.strip(), batch))
                except DocumentError as exc:
                    for batch in staged_batches:
                        if batch.folder.exists():
                            batch.discard()
                    raise APIError(ErrorCode.INVALID_UPLOAD, str(exc), 422) from exc
                except BaseException:
                    for batch in staged_batches:
                        if batch.folder.exists():
                            batch.discard()
                    raise
            finally:
                await form.close()
        else:
            media_type = content_type.split(";", 1)[0].strip()
            if media_type != "application/json":
                raise APIError(
                    ErrorCode.INVALID_REQUEST,
                    ErrorMessage.REQUESTS_MUST_USE_APPLICATION_JSON,
                    415,
                )
            raw_chunks: list[bytes] = []
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > _JSON_BATCH_MAX_BYTES:
                    raise APIError(
                        ErrorCode.UPLOAD_TOO_LARGE, ErrorMessage.REQUEST_BODY_IS_TOO_LARGE, 413
                    )
                raw_chunks.append(chunk)
            try:
                body = BatchChatRequest.model_validate(json.loads(b"".join(raw_chunks)))
            except (ValueError, ValidationError) as exc:
                raise APIError(
                    ErrorCode.INVALID_REQUEST, ErrorMessage.INVALID_ATTACHMENT_OR_MESSAGE, 422
                ) from exc
            entries = [(item.submission_id, item.message.strip(), None) for item in body.items]
        try:
            result = await asyncio.to_thread(
                directory.submit_batch_once,
                view_key(request),
                entries,
                body.session_id,
            )
            return JSONResponse(result, status_code=202)
        except BaseException:
            for batch in staged_batches:
                if batch.folder.exists():
                    batch.discard()
            raise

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
                max_files=ATTACHMENT_POLICY.max_files * 4,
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
            body = AttachmentChatRequest(
                message=message.strip(),
                session_id=session_id,
                submission_id=submission_id,
            )
            batch = None
            try:
                batch = await asyncio.to_thread(
                    AttachmentBatch.stage,
                    paths.attachments_dir,
                    [(item.filename or "", item.file) for item in uploads],
                )
                # 上传时即完成文档抽取；无法读取的文件在消息发送前直接返回 422。
                await asyncio.to_thread(batch.parse_documents, paths)
            except DocumentError as exc:
                if batch is not None:
                    batch.discard()
                raise APIError(ErrorCode.INVALID_UPLOAD, str(exc), 422) from exc
            except BaseException:
                if batch is not None:
                    batch.discard()
                raise
        finally:
            await form.close()
        try:
            return await stream_reply(request, body, batch, replace=replace)
        except BaseException:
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
                directory.submit_once,
                view_key(request),
                body.submission_id,
                body.message,
                body.session_id,
                attachments,
            )
            return JSONResponse(receipt, status_code=202)
        if replace is None:
            selected, turn = await asyncio.to_thread(
                directory.submit,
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
        return directory.queue_state(view_key(request))

    @app.post("/api/chat/queue/resume", tags=["chat"])
    def resume_queued(request: Request):
        return channel(request).scheduling.resume_queued()

    @app.patch("/api/chat/queue/{turn_id}", tags=["chat"])
    def update_queued(request: Request, turn_id: int, body: QueuedEditRequest):
        return channel(request).scheduling.update_queued(turn_id, body.message)

    @app.post("/api/chat/queue/{turn_id}/insert", status_code=204, tags=["chat"])
    async def promote_queued(request: Request, turn_id: int):
        outcome = await asyncio.to_thread(channel(request).scheduling.promote_queued, turn_id)
        if outcome == "queued":
            return JSONResponse({"status": "queued"}, status_code=202)
        return Response(status_code=204)

    @app.delete("/api/chat/queue/{turn_id}", status_code=204, tags=["chat"])
    def remove_queued(request: Request, turn_id: int):
        channel(request).scheduling.remove_queued(turn_id)

    @app.get("/api/chat/turns/{turn_id}", tags=["chat"])
    async def replay(request: Request, turn_id: int, after: int = Query(0, ge=0)):
        selected = channel(request)
        turn = selected.scheduling.registry.get(turn_id, selected.conversation.current_id)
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
        outcome = await asyncio.to_thread(
            channel(request).scheduling.insert, body.turn_id, body.session_id, body.message
        )
        if outcome == "queued":
            return JSONResponse({"status": "queued"}, status_code=202)
        return Response(status_code=204)

    @app.post("/api/chat/retry", tags=["web"])
    async def retry(request: Request, body: RetryRequest):
        selected = channel(request)
        turn = await asyncio.to_thread(selected.scheduling.retry, body.session_id, body.message_id)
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

    @app.post("/api/chat/cancel", response_model=CancelResponse, tags=["web"])
    async def cancel(request: Request, body: CancelRequest):
        selected = channel(request)
        cancelled = selected.cancel(body.turn_id)
        return CancelResponse(
            cancelled=cancelled,
            turn_id=body.turn_id,
            active_turn_id=selected.active_turn_id(),
        )
