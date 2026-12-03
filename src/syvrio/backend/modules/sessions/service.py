"""会话模块对外服务入口：为跨模块提供只读查询工厂，不暴露内部 repo 实现。"""

from __future__ import annotations

from pathlib import Path

from syvrio.backend.domain.model.paths import SyvrioPaths

from .repo.query import SessionQuery


def open_session_query(vault: Path | SyvrioPaths) -> SessionQuery:
    """打开只读会话查询视图，供跨模块读取会话与附件状态。"""
    return SessionQuery(vault)
