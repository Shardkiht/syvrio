"""定位浏览器资源包，提供静态资源和客户端路由。"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path

from fastapi.responses import FileResponse, Response
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES

from syvrio.backend.entries.http.http import error_response

from ...backend.shared.errors import ErrorCode, ErrorMessage

# 带内容哈希的构建产物内容不会再变，可以长期缓存；其余入口必须每次核对，
# 否则发版后浏览器会一直拿旧页面。
_IMMUTABLE = "public, max-age=31536000, immutable"
_REVALIDATE = "no-cache"
# Vite 默认用 8 位 base64url 内容哈希，产物名形如 index-cCKYEHGt.js 或 TopicBrowser-D-YV1EZj.js。
_HASH_LENGTH = 8
_HASH_SEGMENT = re.compile(r"[A-Za-z0-9_-]+")


def _is_hashed(name: str) -> bool:
    """判断文件名是否带 Vite 内容哈希：扩展名前恰好 8 位哈希，且其中含大写字母或数字。

    只看"有一段 8 位以上的字母数字"会把 assets/some-component.js 这类普通文件名误判成不可变资源。
    """
    stem, dot, _ = name.rpartition(".")
    if not dot or len(stem) <= _HASH_LENGTH or stem[-_HASH_LENGTH - 1] != "-":
        return False
    segment = stem[-_HASH_LENGTH:]
    if not _HASH_SEGMENT.fullmatch(segment):
        return False
    return any(char.isupper() or char.isdigit() for char in segment)


def _compressible(media_type: str) -> bool:
    """与 GZipMiddleware 的排除规则保持一致：被排除的类型不会被压缩，304 也就无需带 Vary。"""
    base = media_type.partition(";")[0].strip().lower()
    if not base:
        return False
    candidates = {base, f"{base.partition('/')[0]}/*"}
    if base.startswith("application/grpc+"):
        candidates.add("application/grpc")
    return candidates.isdisjoint(DEFAULT_EXCLUDED_CONTENT_TYPES)


def _weak(value: str) -> str:
    return value[2:] if value.startswith("W/") else value


def _header(headers: Mapping[str, str] | None, name: str) -> str | None:
    if not headers:
        return None
    direct = headers.get(name)
    if direct is not None:
        return direct
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _if_none_match(header: str | None, etag: str) -> bool:
    """按弱比较判断 If-None-Match 是否命中当前 ETag。"""
    if not header:
        return False
    candidates = [value.strip() for value in header.split(",")]
    return "*" in candidates or any(_weak(value) == _weak(etag) for value in candidates)


class WebAssets:
    def __init__(self, directory: Path | None = None) -> None:
        configured = os.environ.get("SYVRIO_WEB_STATIC")
        self.root = (
            directory or (Path(configured) if configured else Path(__file__).parent / "static")
        ).resolve()

    @classmethod
    def bundled(cls) -> WebAssets:
        """定位随当前安装包分发的静态资源目录，不受 SYVRIO_WEB_STATIC 环境变量影响。"""
        return cls(Path(__file__).parent / "static")

    @property
    def ready(self) -> bool:
        return (self.root / "index.html").is_file()

    def serve(self, full_path: str, headers: Mapping[str, str] | None = None) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            return error_response(ErrorCode.NOT_FOUND, ErrorMessage.NOT_FOUND, 404)
        if not self.ready:
            return error_response(
                ErrorCode.ASSETS_MISSING,
                ErrorMessage.WEB_ASSETS_ARE_NOT_BUILT_RUN_SCRIPTS_BUILD_WEB_PY,
                503,
            )
        candidate = (self.root / full_path).resolve()
        if self.root in candidate.parents and candidate.is_file():
            target = candidate
            media_type = "application/manifest+json" if candidate.suffix == ".webmanifest" else None
        else:
            target = self.root / "index.html"
            media_type = None
        relative = target.relative_to(self.root).as_posix()
        immutable = relative.startswith("assets/") and _is_hashed(target.name)
        cache_control = _IMMUTABLE if immutable else _REVALIDATE
        # 传入 stat_result 让 ETag 在构造时就绪，命中 If-None-Match 时可以直接回 304。
        # 200 响应不自己写 Vary：GZipMiddleware 压缩时会补，重复写会变成 "Accept-Encoding, Accept-Encoding"。
        response = FileResponse(
            target,
            media_type=media_type,
            stat_result=target.stat(),
            headers={"Cache-Control": cache_control},
        )
        etag = response.headers["etag"]
        if _if_none_match(_header(headers, "if-none-match"), etag):
            # 304 不带正文，但必须回 ETag 和缓存策略，客户端据此续期。
            # Vary 只在资源确实会被压缩时补上，与 200 响应保持对称。
            revalidated = {
                "ETag": etag,
                "Last-Modified": response.headers["last-modified"],
                "Cache-Control": cache_control,
            }
            if _compressible(response.headers.get("content-type", "")):
                revalidated["Vary"] = "Accept-Encoding"
            return Response(status_code=304, headers=revalidated)
        return response
