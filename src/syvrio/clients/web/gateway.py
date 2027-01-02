"""将浏览器请求转发到本地常驻服务的网页监听入口。"""

from __future__ import annotations

import asyncio
import json
import posixpath
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from starlette.middleware.gzip import GZipMiddleware

from syvrio.backend.entries.http.http import guard_hosts

from .assets import WebAssets
from .http import gateway_error, web_hosts
from .ngrok_route import GatewayActivity

# 故意不透传 accept-encoding：httpx 会自动解压并改写 content-encoding，与上游响应头冲突。
# 压缩统一在网关出口由 GZipMiddleware 完成，它默认排除 text/event-stream，不会缓冲 SSE。
_REQUEST_HEADERS = {
    "accept",
    "content-type",
    "content-length",
    "if-none-match",
    "if-range",
    "range",
    "x-syvrio-view",
    "x-syvrio-edit",
}
_HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "proxy-connection", "upgrade"}
_API_DOCS = {"openapi.json", "docs", "docs/oauth2-redirect", "redoc"}
# GZipMiddleware 只对一次性到达的正文应用 minimum_size，流式响应的首块带 more_body=True 会绕过它，
# 把几十字节的 JSON 也压一遍（80 字节压完约 96 字节）。常驻服务只返回 JSON 与 SSE，没有大体积下载，
# 所以除 SSE 和声明超过该体积的响应外都先读完整正文，让压缩阈值正常生效。
_BUFFER_LIMIT = 1 << 20
_SETTINGS_BODY_LIMIT = 64 * 1024
_FORBIDDEN_PATH_TOKENS = (b"..", b"\\", b"%2e", b"%2f", b"%5c")


def create_gateway(
    base: str,
    host: str,
    domains: list[str] | None = None,
    *,
    locate: Callable[[], tuple[str, str] | None] | None = None,
    static_dir: Path | None = None,
    token: str | None = None,
) -> FastAPI:
    assets = WebAssets(static_dir)
    upstream = httpx.URL(base)

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(
            trust_env=False, timeout=httpx.Timeout(None, connect=5)
        ) as client:
            app.state.client = client
            yield

    gateway = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)
    gateway.add_middleware(GZipMiddleware, compresslevel=6)
    guard_hosts(gateway, host, web_hosts(domains))
    gateway.state.activity = GatewayActivity()
    gateway.state.route_controller = None

    @gateway.api_route(
        "/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    )
    async def forward(request: Request, path: str):
        nonlocal upstream, token
        raw_route = request.scope.get("raw_path", b"")
        raw_bytes = (
            raw_route if isinstance(raw_route, bytes) else str(raw_route).encode("utf-8", "replace")
        )
        lowered = raw_bytes.lower()
        if any(token in lowered for token in _FORBIDDEN_PATH_TOKENS):
            return gateway_error("not_found", "Not found.", 404)
        normalized = posixpath.normpath("/" + path.lstrip("/"))
        normalized_path = "" if normalized == "/" else normalized.lstrip("/")
        route_segments = [
            segment for segment in raw_bytes.split(b"/") if segment not in {b"", b"."}
        ]
        normalized_route = b"/" + b"/".join(route_segments)

        activity = getattr(request.app.state, "activity", None)
        if not isinstance(activity, GatewayActivity):
            activity = GatewayActivity()
            request.app.state.activity = activity
        controller = getattr(request.app.state, "route_controller", None)
        activity.enter(request.method, normalized_path)
        release_deferred = False

        def release_request() -> None:
            # 控制类请求触发的热切/快照不应把自己算作阻塞排空的在途请求。
            nonlocal release_deferred
            if not release_deferred:
                release_deferred = True
                activity.leave(is_stream=False)

        try:
            if normalized_path.startswith("api/resident"):
                return gateway_error("not_found", "Not found.", 404)
            if (
                normalized_path != "api"
                and not normalized_path.startswith("api/")
                and normalized_path not in _API_DOCS
            ):
                if request.method in {"GET", "HEAD"}:
                    return assets.serve(normalized_path, request.headers)
                return gateway_error("http_error", "Method Not Allowed", 405)
            route = normalized_route
            query = request.scope.get("query_string", b"")
            url = upstream.copy_with(raw_path=route + (b"?" + query if query else b""))
            headers = {
                key: value
                for key, value in request.headers.items()
                if key.lower() in _REQUEST_HEADERS
            }
            # 软件更新接口仅接受来自回环网关的授权，包括经 GitHub 验证的分享入口。
            # 不转发浏览器令牌。
            admin = normalized_path == "api/update" and host in {"localhost", "127.0.0.1", "::1"}
            if admin and token:
                headers["X-Syvrio-Token"] = token
            probe_settings = (
                controller is not None
                and normalized_path == "api/settings/remote/probe"
                and request.method == "POST"
            )
            put_settings = (
                controller is not None
                and normalized_path == "api/settings/remote"
                and request.method == "PUT"
            )
            get_settings = (
                controller is not None
                and normalized_path == "api/settings/remote"
                and request.method == "GET"
            )
            body_bytes: bytes | None = None
            if probe_settings or put_settings:
                chunks: list[bytes] = []
                total = 0
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > _SETTINGS_BODY_LIMIT:
                        return gateway_error("upload_too_large", "Request body is too large.", 413)
                    chunks.append(chunk)
                body_bytes = b"".join(chunks)
            if probe_settings and body_bytes:
                media_type = (
                    request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                )
                if media_type != "application/json":
                    return gateway_error(
                        "unsupported_media_type",
                        "Content-Type must be application/json.",
                        415,
                    )
            if probe_settings:
                try:
                    payload = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
                except (UnicodeDecodeError, ValueError, TypeError):
                    payload = {}
                switch = bool(payload.get("switch")) if isinstance(payload, dict) else False
                release_request()
                try:
                    result = await controller.probe_now(switch=switch)
                except Exception:
                    return gateway_error("http_error", "Failed to probe remote settings.", 500)
                if not isinstance(result, dict):
                    result = controller.snapshot()
                return JSONResponse(result)
            client = request.app.state.client
            if body_bytes is not None:
                outgoing = client.build_request(
                    request.method, url, headers=headers, content=body_bytes
                )
            else:
                outgoing = client.build_request(
                    request.method, url, headers=headers, content=request.stream()
                )
            try:
                response = await client.send(outgoing, stream=True)
            except httpx.ConnectError:
                # 常驻服务重启后临时端口可能变更，只重放可安全重复的请求。
                endpoint = await asyncio.to_thread(locate) if locate else None
                if endpoint:
                    upstream = httpx.URL(endpoint[0])
                    token = endpoint[1]
                    if admin:
                        headers["X-Syvrio-Token"] = token
                if not endpoint or request.method not in {"GET", "HEAD"}:
                    return gateway_error(
                        "backend_unavailable",
                        "The resident backend is unavailable.",
                        503,
                    )
                retry = client.build_request(
                    request.method, upstream.copy_with(raw_path=url.raw_path), headers=headers
                )
                try:
                    response = await client.send(retry, stream=True)
                except httpx.HTTPError:
                    return gateway_error(
                        "backend_unavailable",
                        "The resident backend is unavailable.",
                        503,
                    )
            except httpx.HTTPError:
                return gateway_error(
                    "backend_unavailable", "The resident backend is unavailable.", 503
                )
            if (
                normalized_path == "api/health"
                and request.method == "GET"
                and response.status_code == 200
            ):
                try:
                    await response.aread()
                    health = response.json()
                    health["static_ready"] = assets.ready
                    return JSONResponse(health)
                except (httpx.HTTPError, ValueError, TypeError):
                    return gateway_error(
                        "backend_unavailable",
                        "The resident returned an invalid health response.",
                        503,
                    )
                finally:
                    await response.aclose()
            if (get_settings or put_settings) and response.status_code == 200:
                try:
                    await response.aread()
                    persisted_raw = response.json()
                except (httpx.HTTPError, ValueError, TypeError):
                    return gateway_error(
                        "backend_unavailable",
                        "The resident returned an invalid remote settings response.",
                        503,
                    )
                finally:
                    await response.aclose()
                persisted = persisted_raw if isinstance(persisted_raw, dict) else None
                if get_settings:
                    release_request()
                    return JSONResponse(controller.snapshot(persisted))
                try:
                    payload = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
                except (UnicodeDecodeError, ValueError, TypeError):
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                if "auto_route" in payload:
                    auto_route = payload.get("auto_route")
                elif persisted and "auto_route" in persisted:
                    auto_route = persisted.get("auto_route")
                else:
                    auto_route = bool(getattr(controller, "_auto_route", False))
                if "preferred_route" in payload:
                    preferred_route = payload.get("preferred_route")
                elif persisted and "preferred_route" in persisted:
                    preferred_route = persisted.get("preferred_route")
                else:
                    preferred_route = ""
                try:
                    release_request()
                    await controller.apply_settings(
                        auto_route=bool(auto_route),
                        preferred_route=str(preferred_route or ""),
                    )
                except Exception:
                    return gateway_error("http_error", "Failed to apply remote settings.", 500)
                return JSONResponse(controller.snapshot(persisted))
            headers = {k: v for k, v in response.headers.items() if k not in _HOP_HEADERS}
            content_type = response.headers.get("content-type", "")
            declared = response.headers.get("content-length", "")

            def streaming_response(
                iterator: AsyncIterator[bytes], prefix: tuple[bytes, ...] = ()
            ) -> StreamingResponse:
                nonlocal release_deferred
                activity.mark_stream()
                release_deferred = True
                stream_released = False

                async def release_stream() -> None:
                    # 幂等释放：正常结束、客户端断连与上游异常可能走到不同收尾路径。
                    nonlocal stream_released
                    if stream_released:
                        return
                    stream_released = True
                    try:
                        await response.aclose()
                    finally:
                        activity.leave(is_stream=True)

                async def stream_body() -> AsyncIterator[bytes]:
                    # 上游流异常时 Starlette 会跳过 BackgroundTask，必须在生成器 finally 中释放。
                    try:
                        for chunk in prefix:
                            yield chunk
                        async for chunk in iterator:
                            yield chunk
                    finally:
                        await release_stream()

                return StreamingResponse(
                    stream_body(),
                    status_code=response.status_code,
                    headers=headers,
                    background=BackgroundTask(release_stream),
                )

            if content_type.startswith("text/event-stream") or (
                declared.isdigit() and int(declared) > _BUFFER_LIMIT
            ):
                return streaming_response(response.aiter_raw())

            # 无 Content-Length（chunked）或已声明小体积的响应按块读取并限制缓冲；
            # 超过上限后转为流式透传，避免上游 chunked 大响应占满内存。
            iterator = response.aiter_raw()
            chunks: list[bytes] = []
            total = 0
            exceeded = False
            try:
                while True:
                    try:
                        chunk = await iterator.__anext__()
                    except StopAsyncIteration:
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                    if total > _BUFFER_LIMIT:
                        exceeded = True
                        break
            except httpx.HTTPError:
                await response.aclose()
                return gateway_error(
                    "backend_unavailable", "The resident backend is unavailable.", 503
                )
            except BaseException:
                await response.aclose()
                raise
            if exceeded:
                return streaming_response(iterator, tuple(chunks))
            body = b"".join(chunks)
            if response.status_code >= 400 and not content_type.startswith("application/json"):
                # 隧道/上游返回非 JSON 错误页（HTML 等）：归一化为稳定错误码，前端可映射为本地化文案。
                try:
                    parsed = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError, TypeError):
                    parsed = None
                if not isinstance(parsed, dict) or not isinstance(parsed.get("error"), dict):
                    await response.aclose()
                    return gateway_error(
                        "upstream_error_page",
                        "The gateway returned a non-JSON error response.",
                        response.status_code,
                    )
            return Response(
                content=body,
                status_code=response.status_code,
                headers=headers,
                background=BackgroundTask(response.aclose),
            )
        finally:
            if not release_deferred:
                activity.leave(is_stream=False)

    return gateway
