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


def test_small_api_response_is_neither_compressed_nor_chunked(upstream, static_dir):
    # 流式首块会绕过 GZipMiddleware 的 minimum_size，几十字节的 JSON 压完反而更大。
    gateway = create_gateway(upstream, "127.0.0.1", static_dir=static_dir)
    with TestClient(gateway, base_url=BASE_URL) as browser:
        response = browser.get("/api/tiny", headers={"Accept-Encoding": "gzip"})
        assert response.status_code == 200
        assert "content-encoding" not in response.headers
        assert "vary" not in response.headers
        assert response.headers["content-length"] == str(len(response.content))
        assert response.json() == {"ok": True}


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


def test_assets_serve_matches_if_none_match_case_insensitively(static_dir):
    from syvrio.clients.web.assets import WebAssets

    assets = WebAssets(static_dir)
    first = assets.serve("assets/index-cCKYEHGt.js")
    etag = first.headers["etag"]
    second = assets.serve("assets/index-cCKYEHGt.js", {"If-None-Match": etag})
    assert second.status_code == 304


def test_304_only_carries_vary_when_the_asset_can_be_compressed(browser):
    script = browser.get("/assets/index-cCKYEHGt.js")
    revalidated = browser.get(
        "/assets/index-cCKYEHGt.js", headers={"If-None-Match": script.headers["etag"]}
    )
    assert revalidated.status_code == 304
    assert revalidated.headers["vary"] == "Accept-Encoding"

    # 图片被 GZipMiddleware 排除，200 不带 Vary，304 也不应带。
    icon = browser.get("/apple-touch-icon.png")
    assert icon.status_code == 200 and "vary" not in icon.headers
    icon_again = browser.get(
        "/apple-touch-icon.png", headers={"If-None-Match": icon.headers["etag"]}
    )
    assert icon_again.status_code == 304
    assert "vary" not in icon_again.headers


def test_only_vite_hashed_names_get_immutable_caching(tmp_path: Path):
    from syvrio.clients.web.assets import WebAssets

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    assets = WebAssets(tmp_path)
    expectations = {
        "index-cCKYEHGt.js": True,
        "TopicBrowser-D-YV1EZj.js": True,
        "my-lib-abc12345.js": True,
        "some-component.js": False,
        "plain.js": False,
        "index-cCKYEHGt.js.map": False,
    }
    for name, immutable in expectations.items():
        (tmp_path / "assets" / name).write_text("x", encoding="utf-8")
        response = assets.serve(f"assets/{name}")
        expected = "public, max-age=31536000, immutable" if immutable else "no-cache"
        assert response.headers["cache-control"] == expected, name
