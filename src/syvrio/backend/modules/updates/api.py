"""受管更新模块的 HTTP 路由：更新检查、任务状态与启动。

从 api/http/routes.py 复制的端点与 DTO；装配阶段由 routes 调用
register_update_routes 挂载，resident_token 与 instance_id 必须由装配方
传入（原实现出自 create_api 闭包，模块内无法自行取得）。
"""

from __future__ import annotations

import re
import secrets
import subprocess
from typing import TYPE_CHECKING, Literal

import httpx
from fastapi import FastAPI, Request
from pydantic import BaseModel, StrictBool

from syvrio.backend.shared.http_contracts import APIError

from ...infra.observability.diagnostics import record_event
from ...shared.errors import ErrorCode, ErrorMessage
from . import service as software_update
from .contracts import UpdateProgress
from .installer import UpdateError

if TYPE_CHECKING:
    from syvrio.backend.entries.http.channel import APIChannel


class UpdateJobResponse(BaseModel):
    state: Literal["idle", "running", "failed", "completed"]
    message: str
    progress: UpdateProgress | None = None


class UpdateCheckResponse(UpdateJobResponse):
    current: str
    latest: str
    available: bool
    managed: bool


class UpdateRequest(BaseModel):
    version: str
    confirmed: StrictBool


def register_update_routes(
    app: FastAPI,
    owner: APIChannel,
    *,
    resident_token: str | None = None,
    instance_id: str | None = None,
) -> None:
    """注册受管软件更新端点；owner 是常驻装配通道。"""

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

    def authenticate(request: Request) -> None:
        supplied = request.headers.get("x-syvrio-token", "")
        if not secrets.compare_digest(supplied.encode(), resident_token.encode()):
            raise APIError(ErrorCode.FORBIDDEN, ErrorMessage.LOCAL_CREDENTIALS_REQUIRED, 403)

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
        return update_operation(software_update.start, body.version, owner.service.paths)
