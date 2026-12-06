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

BASE_URL = "http://127.0.0.1:8765"
# 超过 GZipMiddleware 默认的 500 字节下限，确保压缩确实被触发。
_SCRIPT = "console.log('syvrio');\n" * 400


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(
        "<!doctype html><title>Syvrio</title>" + "<!-- entry -->" * 60, encoding="utf-8"
    )
    (tmp_path / "assets" / "index-cCKYEHGt.js").write_text(_SCRIPT, encoding="utf-8")
    (tmp_path / "assets" / "plain.js").write_text(_SCRIPT, encoding="utf-8")
    return tmp_path


@pytest.fixture
def browser(static_dir: Path):
    gateway = create_gateway("http://127.0.0.1:1", "127.0.0.1", static_dir=static_dir)
    with TestClient(gateway, base_url=BASE_URL) as client:
        yield client


@pytest.fixture
def upstream():
    """真实上游：提供一个大 JSON 响应和一个 SSE 流。"""
    app = FastAPI()

    @app.get("/api/report")
    async def report():
        return JSONResponse({"rows": [{"id": index, "text": "x" * 40} for index in range(40)]})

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


def test_hashed_asset_is_gzipped_and_immutable(browser):
    response = browser.get("/assets/index-cCKYEHGt.js", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers["content-encoding"] == "gzip"
    assert response.headers["vary"] == "Accept-Encoding"
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    # TestClient 会自动解压，正文必须与源文件一致。
    assert response.text == _SCRIPT


def test_hashed_asset_returns_304_without_a_body(browser):
    first = browser.get("/assets/index-cCKYEHGt.js", headers={"Accept-Encoding": "gzip"})
    etag = first.headers["etag"]
    assert etag

    second = browser.get(
        "/assets/index-cCKYEHGt.js",
        headers={"Accept-Encoding": "gzip", "If-None-Match": etag},
    )
    assert second.status_code == 304
    assert second.content == b""
    assert second.headers["etag"] == etag
    assert second.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert "content-encoding" not in second.headers

    # 弱比较与列表形式同样命中。
    listed = browser.get(
        "/assets/index-cCKYEHGt.js", headers={"If-None-Match": f'"other", W/{etag}'}
    )
    assert listed.status_code == 304
    stale = browser.get("/assets/index-cCKYEHGt.js", headers={"If-None-Match": '"outdated"'})
    assert stale.status_code == 200 and stale.text == _SCRIPT


def test_entry_documents_always_revalidate(browser):
    for path in ("/", "/sessions/42"):
        response = browser.get(path, headers={"Accept-Encoding": "gzip"})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["vary"] == "Accept-Encoding"
        again = browser.get(path, headers={"If-None-Match": response.headers["etag"]})
        assert again.status_code == 304 and again.content == b""


def test_unhashed_asset_under_assets_is_not_cached_forever(browser):
    response = browser.get("/assets/plain.js", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


def test_json_api_response_is_gzipped(upstream, static_dir):
    gateway = create_gateway(upstream, "127.0.0.1", static_dir=static_dir)
    with TestClient(gateway, base_url=BASE_URL) as browser:
        response = browser.get("/api/report", headers={"Accept-Encoding": "gzip"})
        assert response.status_code == 200
        assert response.headers["content-encoding"] == "gzip"
        assert response.headers["vary"] == "Accept-Encoding"
        assert len(response.json()["rows"]) == 40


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


def test_assets_serve_matches_if_none_match_case_insensitively(static_dir):
    from syvrio.clients.web.assets import WebAssets

    assets = WebAssets(static_dir)
    first = assets.serve("assets/index-cCKYEHGt.js")
    etag = first.headers["etag"]
    second = assets.serve("assets/index-cCKYEHGt.js", {"If-None-Match": etag})
    assert second.status_code == 304
