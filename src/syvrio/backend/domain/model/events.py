"""跨层流式事件与上传传输 DTO（Pydantic 契约），与纯 dataclass 业务模型分离。"""

from __future__ import annotations

from typing import Literal

from pydantic import Base64Bytes, BaseModel, ConfigDict

__all__ = [
    "EventType",
    "MessageAttachment",
    "TurnEvent",
    "UploadedImportDocument",
]


EventType = Literal[
    "start",
    "message_saved",
    "message_inserted",
    "reasoning_delta",
    "reasoning_end",
    "content_delta",
    "tool_start",
    "tool_end",
    "event",
    "progress",
    "compaction",
    "done",
    "cancelled",
    "failed",
]


class MessageAttachment(BaseModel):
    id: str
    name: str
    media_type: str
    size: int


class TurnEvent(BaseModel):
    """与供应商无关的对话事件，序号在各回合内独立递增。"""

    seq: int
    type: EventType
    turn_id: int | None = None
    session_id: str | None = None
    message_id: str | None = None
    attachments: list[MessageAttachment] | None = None
    # 短暂保留的正文和思考增量、工具展示信息及错误消息。
    text: str = ""
    name: str | None = None
    seconds: float | None = None
    # 每个模型请求独占一个阶段，避免混入其他工具轮次的思考内容。
    phase: int | None = None
    steps: int | None = None
    estimated_tokens: int | None = None
    message: str | None = None
    # tool_end 携带的结果中，False 表示失败，None 表示未知。
    ok: bool | None = None


class UploadedImportDocument(BaseModel):
    """本地导入接口的单条上传记录（NDJSON 行）。"""

    model_config = ConfigDict(extra="forbid")
    name: str
    content: Base64Bytes = b""
    read_error: str = ""
