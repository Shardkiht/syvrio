"""Vault 模块的 HTTP 路由：根目录文档（SOUL.md）的读取与保存。"""

from __future__ import annotations

from threading import Lock

from fastapi import FastAPI
from pydantic import BaseModel, Field, StrictBool

from syvrio.backend.shared.http_contracts import APIError

from ...shared.errors import ErrorCode, ErrorMessage
from ...shared.paths import SyvrioPaths
from ...shared.tokens import estimate_tokens
from .files import (
    DEFAULT_PERSONA,
    SOUL_MAX_TOKENS,
    read_soul_document,
    save_soul_document,
)


class SoulDocument(BaseModel):
    text: str
    exists: bool
    default_text: str
    tokens: int
    max_tokens: int
    truncated: bool


class SaveSoulRequest(BaseModel):
    text: str = Field(max_length=200_000)
    confirmed: StrictBool


def _build_soul_document(text: str, exists: bool) -> SoulDocument:
    tokens = estimate_tokens(text.strip()) if text.strip() else 0
    return SoulDocument(
        text=text,
        exists=exists,
        default_text=DEFAULT_PERSONA,
        tokens=tokens,
        max_tokens=SOUL_MAX_TOKENS,
        truncated=tokens > SOUL_MAX_TOKENS,
    )


def register_vault_routes(app: FastAPI, *, paths: SyvrioPaths) -> None:
    """注册 Vault 文档端点；所有写入必须经前端二次确认后原子落盘。"""
    soul_lock = Lock()

    @app.get("/api/soul", response_model=SoulDocument, tags=["web"])
    def read_soul() -> SoulDocument:
        with soul_lock:
            try:
                text, exists = read_soul_document(paths.vault_dir)
            except ValueError as exc:
                raise APIError(ErrorCode.INVALID_REQUEST, str(exc), 422) from exc
        return _build_soul_document(text, exists)

    @app.put("/api/soul", response_model=SoulDocument, tags=["web"])
    def write_soul(body: SaveSoulRequest) -> SoulDocument:
        if not body.confirmed:
            raise APIError(
                ErrorCode.CONFIRMATION_REQUIRED, ErrorMessage.CONFIRM_BEFORE_SAVING_SOUL, 409
            )
        with soul_lock:
            try:
                saved = save_soul_document(paths.vault_dir, body.text)
            except ValueError as exc:
                raise APIError(ErrorCode.INVALID_REQUEST, str(exc), 422) from exc
        return _build_soul_document(saved, True)
