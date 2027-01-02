"""网关错误归一化：非 JSON 错误页转稳定错误码，标准 JSON 错误原样转发。"""

from __future__ import annotations

import socket
import threading

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.testclient import TestClient

from syvrio.clients.web.gateway import create_gateway

pytestmark = pytest.mark.web


@pytest.fixture
def upstream():
    app = FastAPI()

    @app.get("/api/html-error")
    async def html_error():
        return Response(
            "<html><body>bad gateway</body></html>", status_code=502, media_type="text/html"
        )

    @app.get("/api/json-error")
    async def json_error():
        return JSONResponse(
            {
                "error": {
                    "code": "session_generating",
                    "message": "Session is generating or has queued tasks; try again later.",
                }
            },
            status_code=409,
        )

    @app.get("/api/ok")
    async def ok():
        return JSONResponse({"ok": True})

    @app.get("/api/chunked-large")
    async def chunked_large():
        async def chunks():
            for _ in range(20):
                yield b"x" * (64 * 1024)

        return StreamingResponse(chunks(), media_type="application/octet-stream")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="warning")
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        while not server.started:
            threading.Event().wait(0.05)
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=5)


def test_non_json_error_page_is_normalized_to_stable_code(upstream, tmp_path):
    gateway = create_gateway(upstream, "127.0.0.1", static_dir=tmp_path)
    with TestClient(gateway, base_url="http://127.0.0.1:8746") as browser:
        response = browser.get("/api/html-error")
    assert response.status_code == 502
    body = response.json()
    assert body["error"]["code"] == "upstream_error_page"
    assert "message" in body["error"]


def test_structured_json_error_is_forwarded_unchanged(upstream, tmp_path):
    gateway = create_gateway(upstream, "127.0.0.1", static_dir=tmp_path)
    with TestClient(gateway, base_url="http://127.0.0.1:8746") as browser:
        response = browser.get("/api/json-error")
    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "session_generating",
            "message": "Session is generating or has queued tasks; try again later.",
        }
    }


class _TrackingResponse:
    def __init__(
        self,
        body: bytes = b"",
        *,
        status_code: int = 200,
        headers: dict | None = None,
        chunks: list[bytes] | None = None,
        error: Exception | None = None,
    ):
        self.status_code = status_code
        self.headers = httpx.Headers(headers or {})
        self._body = body
        self._chunks = chunks
        self._error = error
        self.closed = 0

    async def aiter_raw(self):
        if self._chunks is not None:
            for chunk in self._chunks:
                yield chunk
        elif self._body:
            yield self._body
        if self._error is not None:
            raise self._error

    async def aclose(self):
        self.closed += 1


class _TrackingClient:
    def __init__(self, response: _TrackingResponse, urls: list[str] | None = None):
        self.response = response
        self.urls = urls if urls is not None else []

    def build_request(self, method, url, headers=None, content=None):
        self.urls.append(str(url))
        return {"method": method, "url": str(url)}

    async def send(self, request, stream=False):
        return self.response


async def _raw_request(app, method: str, raw_path: bytes) -> int:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": raw_path.decode("latin-1"),
        "raw_path": raw_path,
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"127.0.0.1")],
        "server": ("127.0.0.1", 8746),
        "client": ("127.0.0.1", 12345),
    }
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    return next(m["status"] for m in messages if m["type"] == "http.response.start")


def test_large_chunked_response_streams_without_unbounded_buffering(upstream, tmp_path):
    gateway = create_gateway(upstream, "127.0.0.1", static_dir=tmp_path)
    with TestClient(gateway, base_url="http://127.0.0.1:8746") as browser:
        response = browser.get("/api/chunked-large", headers={"Accept-Encoding": "identity"})
    assert response.status_code == 200
    assert len(response.content) == 20 * 64 * 1024
    assert response.content[:4] == b"xxxx"


async def test_gateway_blocks_resident_path_folding_and_forwards_normalized_paths():
    calls: list[str] = []
    gateway = create_gateway("http://backend.local", host="127.0.0.1")
    response = _TrackingResponse(b'{"ok": true}', headers={"content-type": "application/json"})
    gateway.state.client = _TrackingClient(response, calls)
    for raw in (
        b"/api/foo/../resident/shutdown",
        b"/api/./resident/shutdown",
        b"/api//resident/shutdown",
        b"/api/%2e%2e/resident/shutdown",
        b"/api/%2E/resident/shutdown",
        b"/api/%2fresident/shutdown",
        b"/api/..\\resident/shutdown",
    ):
        assert await _raw_request(gateway, "POST", raw) == 404
    assert calls == []
    assert await _raw_request(gateway, "GET", b"/api//health-check") == 200
    assert await _raw_request(gateway, "GET", b"/api/./health-check") == 200
    assert calls == [
        "http://backend.local/api/health-check",
        "http://backend.local/api/health-check",
    ]


async def test_probe_settings_requires_json_content_type_and_bounded_body():
    class Controller:
        def __init__(self):
            self.probes: list[bool] = []

        async def probe_now(self, *, switch: bool = False):
            self.probes.append(switch)
            return {"ok": True}

        def snapshot(self, persisted=None):
            return {"ok": True}

        async def apply_settings(self, **kwargs):
            return {"ok": True}

    gateway = create_gateway("http://backend.local", host="127.0.0.1")
    controller = Controller()
    gateway.state.route_controller = controller
    transport = httpx.ASGITransport(app=gateway)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        rejected = await client.post(
            "/api/settings/remote/probe",
            content=b'{"switch": true}',
            headers={"content-type": "text/plain"},
        )
        assert rejected.status_code == 415
        assert controller.probes == []
        oversized = await client.post(
            "/api/settings/remote/probe",
            content=b"{" + b" " * (64 * 1024) + b"}",
            headers={"content-type": "application/json"},
        )
        assert oversized.status_code == 413
        accepted = await client.post("/api/settings/remote/probe", json={"switch": True})
        assert accepted.status_code == 200
        assert controller.probes == [True]


async def test_gateway_closes_upstream_response_on_error_page_and_read_failure():
    gateway = create_gateway("http://backend.local", host="127.0.0.1")
    error_page = _TrackingResponse(
        chunks=[b"<html>bad gateway</html>"],
        status_code=502,
        headers={"content-type": "text/html"},
    )
    gateway.state.client = _TrackingClient(error_page)
    transport = httpx.ASGITransport(app=gateway)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        response = await client.get("/api/fail")
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_error_page"
    assert error_page.closed == 1
    assert gateway.state.activity.in_flight == 0

    broken = _TrackingResponse(
        chunks=[b"partial"],
        headers={"content-type": "application/json"},
        error=httpx.ReadError("synthetic read failure"),
    )
    gateway.state.client = _TrackingClient(broken)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        response = await client.get("/api/broken")
    assert response.status_code == 503
    assert broken.closed == 1
    assert gateway.state.activity.in_flight == 0
