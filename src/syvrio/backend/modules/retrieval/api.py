"""检索模块的 HTTP 路由。

retrieval 没有独立的 HTTP 端点：检索管线只在 memory 召回链路内部使用。
本文件只提供装配阶段统一调用的注册入口，保持与其他模块
``register_<module>_routes(app, owner)`` 的形状一致。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

    from syvrio.backend.entries.http.channel import APIChannel


def register_retrieval_routes(app: FastAPI, owner: APIChannel) -> None:
    """注册检索模块端点；当前无 HTTP 端点，保留统一装配入口。"""
    del app, owner
