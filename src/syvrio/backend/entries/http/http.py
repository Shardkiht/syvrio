"""两个 HTTP 监听入口共用的主机信任规则和 JSON 错误响应。"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from syvrio.backend.modules.contracts import ErrorCode, ErrorMessage

from .models import ApiErrorResponse, ErrorDetail

STATE_MODIFYING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_WILDCARD_HOSTS = frozenset({"", "0.0.0.0", "::", "::0", "0:0:0:0:0:0:0:0"})


def _hostname(value: str) -> str:
    """提取 Host 或 Origin 中不含端口的主机名，以便跨代理比较。"""
    value = value.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else value
    if ":" in value:
        return value.rsplit(":", 1)[0]
    return value


def _parse_host(value: str) -> tuple[str, int | None] | None:
    """拆分 Host 头的主机名与显式端口；非法格式或端口返回 None。"""
    value = value.strip().lower()
    if not value:
        return "", None
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            return None
        host = value[1:end]
        rest = value[end + 1 :]
        if not rest:
            return host, None
        if not rest.startswith(":"):
            return None
        port_text = rest[1:]
    elif ":" in value:
        if value.count(":") != 1:
            return None
        host, port_text = value.rsplit(":", 1)
    else:
        return value, None
    if not port_text.isdigit():
        return None
    port = int(port_text)
    if not 0 < port <= 65535:
        return None
    return host, port


def _allowed_hosts(host: str, extra: list[str] | None = None) -> frozenset[str]:
    values: set[str] = {"localhost", "127.0.0.1", "::1"}
    for item in (host, *(extra or [])):
        value = item.strip().lower()
        if value.startswith("[") and "]" in value:
            value = value[1 : value.find("]")]
        if value and value not in _WILDCARD_HOSTS:
            values.add(value)
    return frozenset(values)


def _origin_allowed(origin: str, trusted: frozenset[str], host_header: str) -> bool:
    try:
        parsed = urlsplit(origin.strip())
        if parsed.scheme not in {"http", "https"}:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        origin_host = parsed.hostname
        origin_port = parsed.port
    except ValueError:
        return False
    parsed_host = _parse_host(host_header)
    if parsed_host is None:
        return False
    request_host, request_port = parsed_host
    if not origin_host or origin_host.lower() not in trusted:
        return False
    if request_host not in trusted:
        return False
    if request_port is None:
        return origin_port is None
    effective_port = origin_port
    if effective_port is None:
        effective_port = 443 if parsed.scheme == "https" else 80
    return effective_port == request_port


def error_response(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content=ApiErrorResponse(error=ErrorDetail(code=code, message=message)).model_dump(),
    )


def guard_hosts(app: FastAPI, host: str, extra: list[str] | None = None) -> None:
    """两个监听入口的所有路由使用同一套 Host 和 Origin 策略。"""
    trusted = _allowed_hosts(host, extra)

    @app.middleware("http")
    async def check_request(request: Request, call_next):
        host_header = request.headers.get("host", "")
        parsed_host = _parse_host(host_header)
        if parsed_host is None:
            return error_response(
                ErrorCode.UNTRUSTED_HOST, ErrorMessage.THIS_HOST_IS_NOT_ALLOWED, 403
            )
        request_host, _ = parsed_host
        if request_host not in trusted:
            return error_response(
                ErrorCode.UNTRUSTED_HOST, ErrorMessage.THIS_HOST_IS_NOT_ALLOWED, 403
            )
        origin = request.headers.get("origin")
        if (
            request.method in STATE_MODIFYING
            and origin
            and not _origin_allowed(origin, trusted, host_header)
        ):
            return error_response(
                ErrorCode.UNTRUSTED_ORIGIN, ErrorMessage.CROSS_SITE_WRITE_REJECTED, 403
            )
        return await call_next(request)
