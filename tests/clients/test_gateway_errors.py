"""网关错误归一化：非 JSON 错误页转稳定错误码，标准 JSON 错误原样转发。"""

from __future__ import annotations

import socket
import threading

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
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
