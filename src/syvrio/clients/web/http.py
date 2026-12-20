"""除回环主机外允许浏览器使用的自定义主机名与网关错误响应。"""

from __future__ import annotations

import os

from fastapi.responses import JSONResponse


def web_hosts(extra: list[str] | None = None) -> list[str]:
    return [*(extra or ()), *os.environ.get("SYVRIO_WEB_ALLOWED_HOSTS", "").split(",")]


def gateway_error(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)
