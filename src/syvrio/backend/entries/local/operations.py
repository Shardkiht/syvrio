"""本地接口适配层：常驻操作的编排实现见 service.resident，此处仅保留服务入口。"""

from __future__ import annotations

from syvrio.backend.bootstrap.application.resident import ResidentOperations

__all__ = ["ResidentOperations"]
