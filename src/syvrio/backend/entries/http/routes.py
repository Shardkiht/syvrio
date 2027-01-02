"""常驻后端共享的 HTTP 与 SSE 路由。"""

from __future__ import annotations

import asyncio
import re
import secrets
import tempfile
from datetime import datetime, timezone
from typing import Literal

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Lifespan

from syvrio.backend.entries.commands.catalog import parse_command
from syvrio.backend.entries.mcp.writes import MCPWrites
from syvrio.backend.modules.chat import register_agent_routes
from syvrio.backend.modules.contracts import (
    APIError,
    ConfigError,
    ConfigWriteError,
    ConversationError,
    ErrorCode,
    ErrorMessage,
    ModelType,
    UnknownOperationError,
    record_event,
    summarize_llm_usage,
    view_key,
)
from syvrio.backend.modules.memory import register_memory_routes
from syvrio.backend.modules.search import register_search_routes
from syvrio.backend.modules.sessions import register_sessions_routes
from syvrio.backend.modules.system import (
    ShortcutSettingsError,
    current_route_candidates,
    detect_ngrok_environment,
    load_shortcuts,
    normalize_route_key,
    probe_candidates,
    register_update_routes,
    save_shortcuts,
    update_web_share_route,
)

from .api_channel import APIChannel
from .http import error_response, guard_hosts
from .models import (
    ActionResponse,
    CommandCatalogResponse,
    CommandRequest,
    CommandResponse,
    ContextUsageResponse,
    HealthResponse,
    LLMUsageResponse,
    ModelSearchResponse,
    NgrokCandidateInfo,
    NgrokCandidateScore,
    ProviderActionRequest,
    ProviderListResponse,
    RemoteProbeRequest,
    RemoteSettingsResponse,
    RemoteSettingsUpdateRequest,
    ShortcutSettingsRequest,
    ShortcutSettingsResponse,
)
from .views import ClientViews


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

    @app.exception_handler(ConfigError)
    async def _config_error(request: Request, exc: ConfigError):
        record_event("web.config_error", exc)
        if isinstance(exc, ConfigWriteError):
            return error_response(
                ErrorCode.CONFIG_UNWRITABLE,
                ErrorMessage.SETTINGS_COULD_NOT_BE_SAVED_CHECK_THAT_THE_VAULT_DATABASE_IS_WRITABLE,
                422,
            )
        return error_response(
            ErrorCode.INVALID_REQUEST,
            ErrorMessage.CONFIGURATION_IS_INVALID,
            422,
        )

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

        operations, service = owner.local_operations()
        mcp_writes = MCPWrites(service)
        guard_update_writes(app, owner.activity)

        def authenticate(request: Request) -> None:
            supplied = request.headers.get("x-syvrio-token", "")
            if not secrets.compare_digest(supplied.encode(), resident_token.encode()):
                raise APIError(ErrorCode.FORBIDDEN, ErrorMessage.LOCAL_CREDENTIALS_REQUIRED, 403)

        @app.get("/api/resident", include_in_schema=False)
        async def resident_info(request: Request):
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
            except (TypeError, ValueError) as exc:
                # 参数 ValueError 的 message 可读，TypeError 等技术异常不透出原文。
                message = (
                    "Invalid operation parameters." if isinstance(exc, TypeError) else str(exc)
                )
                raise APIError(ErrorCode.INVALID_OPERATION, message, 422) from exc

    @app.get("/api/health", response_model=HealthResponse, tags=["web"])
    async def health(request: Request):
        return channel(request).health(static_ready=static_ready)

    register_update_routes(
        app,
        paths=owner.service.paths,
        is_busy=lambda: owner.activity.background_busy or owner.directory.busy,
        resident_token=resident_token,
        instance_id=instance_id,
    )

    @app.get("/api/context-usage", response_model=ContextUsageResponse, tags=["web"])
    async def context_usage(request: Request, session_id: str | None = None):
        return await asyncio.to_thread(channel(request).context_usage, session_id)

    @app.get("/api/usage/llm", response_model=LLMUsageResponse, tags=["web"])
    async def llm_usage(
        range: Literal["today", "month", "all"] = Query("month"),
    ):
        return await asyncio.to_thread(summarize_llm_usage, owner.service.paths, range_name=range)

    register_memory_routes(
        app,
        memory=owner.app_service.memory,
        work=owner.service.work,
        maintenance_reviews=owner.service.maintenance_reviews,
        background=owner.background,
    )

    register_sessions_routes(
        app,
        host=owner,
        views=views,
        session_query=owner.service.session_query,
        sessions=owner.sessions,
    )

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

    @app.post("/api/settings/providers/{provider}", response_model=ActionResponse, tags=["web"])
    async def provider_action(provider: str, body: ProviderActionRequest):
        return await asyncio.to_thread(owner.provider_action, provider, body)

    @app.get("/api/settings/shortcuts", response_model=ShortcutSettingsResponse, tags=["web"])
    def shortcut_settings():
        return ShortcutSettingsResponse(overrides=load_shortcuts(owner.service.paths))

    @app.put("/api/settings/shortcuts", response_model=ShortcutSettingsResponse, tags=["web"])
    def update_shortcut_settings(body: ShortcutSettingsRequest):
        try:
            overrides = save_shortcuts(owner.service.paths, body.overrides)
        except ShortcutSettingsError as exc:
            raise APIError(ErrorCode.INVALID_REQUEST, str(exc), 422) from exc
        return ShortcutSettingsResponse(overrides=overrides)

    # 常驻进程内缓存最近一次本地测速结果，供远程设置接口在刷新前复用。
    remote_scores: list[dict] = []
    remote_scores_at: str | None = None

    def remote_settings_response() -> RemoteSettingsResponse:
        share = owner.app_service.settings.config.web_share
        env = detect_ngrok_environment()
        try:
            preferred_route = normalize_route_key(share.preferred_route)
        except ValueError:
            preferred_route = ""
        return RemoteSettingsResponse(
            configured=bool(share.domain and share.github_user_id),
            domain=share.domain,
            ngrok_installed=env["ngrok_installed"],
            ngrok_token_configured=env["ngrok_token_configured"],
            share_active=False,
            auto_route=bool(share.auto_route),
            preferred_route=preferred_route,
            candidates=[
                NgrokCandidateInfo(key=key, url=url) for key, url in current_route_candidates()
            ],
            scores=[NgrokCandidateScore(**item) for item in remote_scores],
            scores_at=remote_scores_at,
            runtime=None,
        )

    @app.get("/api/settings/remote", response_model=RemoteSettingsResponse, tags=["web"])
    def remote_settings():
        with owner.scheduling.settings_lock:
            return remote_settings_response()

    @app.put("/api/settings/remote", response_model=RemoteSettingsResponse, tags=["web"])
    def update_remote_settings(body: RemoteSettingsUpdateRequest):
        settings = owner.app_service.settings
        with owner.scheduling.settings_lock:
            try:
                update_web_share_route(
                    settings.config,
                    settings.config_path,
                    auto_route=body.auto_route,
                    preferred_route=body.preferred_route,
                )
            except ConfigError:
                raise
            except ValueError as exc:
                raise APIError(ErrorCode.INVALID_REQUEST, str(exc), 422) from exc
            return remote_settings_response()

    @app.post("/api/settings/remote/probe", response_model=RemoteSettingsResponse, tags=["web"])
    async def probe_remote_settings(body: RemoteProbeRequest | None = None):
        nonlocal remote_scores, remote_scores_at
        _ = body.switch if body else False
        scores = await probe_candidates()
        with owner.scheduling.settings_lock:
            remote_scores = scores
            remote_scores_at = datetime.now(timezone.utc).isoformat()
            return remote_settings_response()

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

    register_agent_routes(
        app,
        directory=owner.directory,
        paths=owner.service.paths,
    )

    register_search_routes(
        app,
        settings=owner.app_service.search_settings,
        guarded=owner.search_settings_operation,
        daemon_needed=owner.warm_search_later,
    )

    return app
