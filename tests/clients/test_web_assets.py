"""网关静态资源的压缩、缓存头与条件请求，以及 SSE 不被压缩。"""

from __future__ import annotations

import socket
import threading
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient

from syvrio.clients.web.gateway import _REQUEST_HEADERS, create_gateway

pytestmark = pytest.mark.web

BASE_URL = "http://127.0.0.1:8746"
# 超过 GZipMiddleware 默认的 500 字节下限，确保压缩确实被触发。
_SCRIPT = "console.log('syvrio');\n" * 400


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(
        "<!doctype html><title>Syvrio</title>" + "<!-- entry -->" * 60, encoding="utf-8"
    )
    # 必须按字节写入：文本模式会把 \n 翻译成 \r\n，网关比对的正文就与 _SCRIPT 不一致。
    (tmp_path / "assets" / "index-cCKYEHGt.js").write_bytes(_SCRIPT.encode("utf-8"))
    (tmp_path / "assets" / "plain.js").write_bytes(_SCRIPT.encode("utf-8"))
    (tmp_path / "apple-touch-icon.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 800)
    return tmp_path


@pytest.fixture
def upstream():
    """真实上游：提供一个大 JSON 响应和一个 SSE 流。"""
    app = FastAPI()

    @app.get("/api/report")
    async def report():
        return JSONResponse({"rows": [{"id": index, "text": "x" * 40} for index in range(40)]})

    @app.get("/api/tiny")
    async def tiny():
        return JSONResponse({"ok": True})

    @app.get("/api/blob")
    async def blob():
        return JSONResponse({"rows": ["y" * 1024 for _ in range(1200)]})

    @app.get("/api/stream")
    async def stream():
        async def events():
            for index in range(3):
                yield f"data: {index}\n\n".encode()

        return StreamingResponse(events(), media_type="text/event-stream")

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


def test_large_api_response_stays_streamed(upstream, static_dir):
    gateway = create_gateway(upstream, "127.0.0.1", static_dir=static_dir)
    with TestClient(gateway, base_url=BASE_URL) as browser:
        with browser.stream("GET", "/api/blob", headers={"Accept-Encoding": "gzip"}) as response:
            assert response.status_code == 200
            assert response.headers["content-encoding"] == "gzip"
            assert "content-length" not in response.headers
            body = b"".join(response.iter_bytes())
        assert len(body) > 1 << 20


def test_sse_stream_is_neither_buffered_nor_compressed(upstream, static_dir):
    gateway = create_gateway(upstream, "127.0.0.1", static_dir=static_dir)
    with TestClient(gateway, base_url=BASE_URL) as browser:
        with browser.stream("GET", "/api/stream", headers={"Accept-Encoding": "gzip"}) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert "content-encoding" not in response.headers
            events = [line for line in response.iter_lines() if line.startswith("data:")]
        assert events == ["data: 0", "data: 1", "data: 2"]


def test_gateway_never_forwards_accept_encoding_to_the_backend():
    # 透传会让 httpx 自动解压并改写 content-encoding，与上游响应头冲突。
    assert "accept-encoding" not in _REQUEST_HEADERS
