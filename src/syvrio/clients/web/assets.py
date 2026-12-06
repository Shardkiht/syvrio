"""定位浏览器资源包，提供静态资源和客户端路由。"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi.responses import FileResponse, Response

from syvrio.backend.entries.http.http import error_response

from ...backend.shared.errors import ErrorCode, ErrorMessage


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

    def serve(self, full_path: str) -> Response:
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
            media_type = "application/manifest+json" if candidate.suffix == ".webmanifest" else None
            return FileResponse(candidate, media_type=media_type)
        return FileResponse(self.root / "index.html")
