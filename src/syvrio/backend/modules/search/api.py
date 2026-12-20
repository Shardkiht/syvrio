"""联网搜索模块的 HTTP 路由：设置视图、路由保存、云端 Key、额度刷新与恢复。

只做协议转换与领域异常到状态码的映射；校验、凭据与配置写入都在
SearchSettingsService 内完成，串行化与后台探活由装配方以回调注入。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel, Field, StrictBool, StrictStr

from syvrio.backend.infra.base.errors import ErrorCode, ErrorMessage
from syvrio.backend.infra.base.http_contracts import APIError

from .models import SearchProviderView, SearchSettingsError, SearchSettingsView
from .service.settings import SearchSettingsService, SettingsUpdate

# 领域拒绝原因 → 错误码、文案模板与状态码；模板参数是供应商 ID 或补充说明。
_REASONS = {
    "unknown_provider": (
        ErrorCode.SEARCH_UNKNOWN_PROVIDER,
        ErrorMessage.UNKNOWN_SEARCH_PROVIDER,
        404,
    ),
    "key_not_supported": (
        ErrorCode.SEARCH_KEY_NOT_SUPPORTED,
        ErrorMessage.SEARCH_PROVIDER_DOES_NOT_USE_AN_API_KEY,
        400,
    ),
    "key_required": (
        ErrorCode.SEARCH_KEY_REQUIRED,
        ErrorMessage.SEARCH_PROVIDER_NEEDS_AN_API_KEY_BEFORE_IT_CAN_BE_ENABLED,
        422,
    ),
    "no_search_provider": (
        ErrorCode.SEARCH_INVALID_ROUTING,
        ErrorMessage.ENABLE_AT_LEAST_ONE_WEB_SEARCH_PROVIDER,
        422,
    ),
    "invalid_names": (
        ErrorCode.SEARCH_INVALID_ROUTING,
        ErrorMessage.PROVIDER_LISTS_MAY_ONLY_CONTAIN_PROVIDER_NAMES,
        422,
    ),
    "invalid_enabled": (
        ErrorCode.SEARCH_INVALID_ROUTING,
        ErrorMessage.ENABLED_MUST_BE_A_BOOLEAN,
        422,
    ),
    "fetch_unsupported": (
        ErrorCode.SEARCH_INVALID_ROUTING,
        ErrorMessage.SEARCH_PROVIDER_CANNOT_FETCH_PAGE_CONTENT,
        422,
    ),
    "fetch_mcp_transport": (
        ErrorCode.SEARCH_INVALID_ROUTING,
        ErrorMessage.OPEN_WEBSEARCH_CANNOT_FETCH_PAGE_CONTENT_OVER_MCP_STDIO_TRANSPORT,
        422,
    ),
    "instance_url": (
        ErrorCode.SEARCH_INVALID_ROUTING,
        ErrorMessage.SEARXNG_IS_NOT_CONFIGURED_SET_SEARXNG_BASE_URL_IN_SEARCH_TOML,
        422,
    ),
    "daemon": (
        ErrorCode.SEARCH_INVALID_ROUTING,
        ErrorMessage.OPEN_WEBSEARCH_CANNOT_RUN_ON_THIS_DEVICE_INSTALL_NODE_JS_OR_START_THE_DAEMON,
        422,
    ),
    "invalid_key": (
        ErrorCode.SEARCH_INVALID_KEY,
        ErrorMessage.THE_API_KEY_MUST_BE_1_TO_CHARACTERS_AND_CONTAIN_NO_CONTROL_CHARACTERS,
        422,
    ),
    "config_unwritable": (
        ErrorCode.SEARCH_CONFIG_UNWRITABLE,
        ErrorMessage.ROUTING_WAS_NOT_SAVED_CHECK_THAT_THE_VAULT_DATABASE_IS_WRITABLE,
        422,
    ),
    "key_save_failed": (
        ErrorCode.SEARCH_CREDENTIAL_STORE,
        ErrorMessage.THE_SYSTEM_CREDENTIAL_STORE_IS_UNAVAILABLE_THE_API_KEY_WAS_NOT_SAVED,
        503,
    ),
    "key_delete_failed": (
        ErrorCode.SEARCH_CREDENTIAL_STORE,
        ErrorMessage.THE_SYSTEM_CREDENTIAL_STORE_IS_UNAVAILABLE_THE_API_KEY_WAS_NOT_DELETED,
        503,
    ),
    "quota_unavailable": (
        ErrorCode.SEARCH_QUOTA_UNAVAILABLE,
        ErrorMessage.QUOTA_FOR_COULD_NOT_BE_READ_TRY_AGAIN_LATER,
        502,
    ),
}
_INTERNAL = (ErrorCode.INTERNAL_ERROR, ErrorMessage.UNKNOWN_ERROR, 500)


class QuotaSnapshotResponse(BaseModel):
    provider: str
    limit: int | None
    remaining: int | None
    reset_at: float | None
    window: str
    # upstream：官方额度接口；headers：正常请求响应头的被动采集。
    source: str
    at: float
    # 数值单位：空串表示计数（次）；usd_cents 表示美分金额。
    unit: str = ""


class ProviderUsageResponse(BaseModel):
    month: str
    search: int
    fetch: int


class SearchProviderResponse(BaseModel):
    id: str
    label: str
    kind: Literal["local", "self_hosted", "cloud"]
    search: bool
    fetch: bool
    # 当前不能抓取的原因；可抓取时为空串。
    fetch_reason: Literal["", "unsupported", "mcp_transport"]
    credential_name: str
    key_required: bool
    # 只报告是否已配置，绝不返回 Key 本身。
    has_key: bool
    auth_mode: Literal["key", "anonymous", "local"]
    paused: bool
    pause_reason: str
    resume_at: float | None
    quota_supported: bool
    quota: QuotaSnapshotResponse | None
    usage: ProviderUsageResponse
    # 本地与自托管供应商是否已具备运行条件；云端供应商恒为 true。
    configured: bool
    # 未就绪的原因；已就绪时为空串。
    unconfigured: Literal["", "instance_url", "daemon"]


class SearchSettingsResponse(BaseModel):
    enabled: bool
    transport: str
    search_providers: list[str]
    fetch_providers: list[str]
    providers: list[SearchProviderResponse]


class SearchUpdateResponse(SearchSettingsResponse):
    # 本次变更后本地 daemon 是否需要在后台探活或启动；只是提示，前端无需等待。
    warm_daemon: bool


class SearchRoutingRequest(BaseModel):
    enabled: StrictBool
    search_providers: list[StrictStr] = Field(max_length=32)
    fetch_providers: list[StrictStr] = Field(max_length=32)


class SearchKeyRequest(BaseModel):
    api_key: StrictStr = Field(min_length=1)


class SearchQuotaResponse(BaseModel):
    # 为 false 表示该供应商没有官方额度接口，quota 只可能是被动采集的响应头快照。
    supported: bool
    quota: QuotaSnapshotResponse | None
    provider: SearchProviderResponse


def _settings(view: SearchSettingsView) -> dict:
    return asdict(view)


def register_search_routes(
    app: FastAPI,
    *,
    settings: SearchSettingsService,
    guarded: Callable[..., object],
    daemon_needed: Callable[[], None] | None = None,
) -> None:
    """注册联网搜索设置端点；guarded 负责与其他设置命令串行，由装配方注入。"""

    def run(function, *args):
        try:
            return guarded(function, *args)
        except SearchSettingsError as exc:
            code, template, status = _REASONS.get(exc.reason, _INTERNAL)
            raise APIError(code, template.format(exc.detail or exc.provider), status) from exc

    def publish(update: SettingsUpdate) -> dict:
        if update.warm_daemon and daemon_needed is not None:
            daemon_needed()
        return {**_settings(update.view), "warm_daemon": update.warm_daemon}

    def set_key(provider_id: str, api_key: str) -> SettingsUpdate:
        # 保存 Key 不改变路由，本地 daemon 的状态保持不变。
        return SettingsUpdate(settings.set_key(provider_id, api_key), False)

    def resume(provider_id: str) -> SettingsUpdate:
        return SettingsUpdate(settings.resume(provider_id), False)

    @app.get("/api/search/settings", response_model=SearchSettingsResponse, tags=["web"])
    def search_settings():
        return _settings(settings.view())

    @app.patch("/api/search/routing", response_model=SearchUpdateResponse, tags=["web"])
    def update_routing(body: SearchRoutingRequest):
        return publish(
            run(settings.apply, body.enabled, body.search_providers, body.fetch_providers)
        )

    @app.post("/api/search/routing/reset", response_model=SearchUpdateResponse, tags=["web"])
    def reset_routing():
        return publish(run(settings.reset))

    @app.put(
        "/api/search/providers/{provider_id}/key",
        response_model=SearchUpdateResponse,
        tags=["web"],
    )
    def put_key(provider_id: str, body: SearchKeyRequest):
        return publish(run(set_key, provider_id, body.api_key))

    @app.delete(
        "/api/search/providers/{provider_id}/key",
        response_model=SearchUpdateResponse,
        tags=["web"],
    )
    def remove_key(provider_id: str):
        return publish(run(settings.remove_key, provider_id))

    @app.post(
        "/api/search/providers/{provider_id}/quota/refresh",
        response_model=SearchQuotaResponse,
        tags=["web"],
    )
    def refresh_quota(provider_id: str):
        view: SearchProviderView = run(settings.refresh_quota, provider_id)
        return {
            "supported": view.quota_supported,
            "quota": asdict(view.quota) if view.quota else None,
            "provider": asdict(view),
        }

    @app.post(
        "/api/search/providers/{provider_id}/resume",
        response_model=SearchUpdateResponse,
        tags=["web"],
    )
    def resume_provider(provider_id: str):
        return publish(run(resume, provider_id))
