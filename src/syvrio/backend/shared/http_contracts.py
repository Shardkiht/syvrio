"""HTTP 协议公共契约：错误类型、视图名与历史条目上限，模块 api 层与 entries 共同依赖的无状态契约。"""

from __future__ import annotations

from uuid import UUID

from .errors import ErrorCode, ErrorMessage, SyvrioError

# 会话异常（ConversationError.code）到 HTTP 状态的集中映射。
# 会话层与 API 边界的默认状态可能不同，故会话映射单独成表；
# 未收录的会话冲突默认 409。
CONVERSATION_STATUS: dict[str, int] = {
    ErrorCode.INVALID_REQUEST: 422,
    ErrorCode.INVALID_TITLE: 422,
    ErrorCode.INVALID_SESSION_ID: 422,
    ErrorCode.EMPTY_MESSAGE: 422,
    ErrorCode.COMMAND_REQUIRED: 422,
    ErrorCode.SESSION_UNREADABLE: 500,
    ErrorCode.SESSION_NOT_FOUND: 404,
    ErrorCode.TURN_UNAVAILABLE: 503,
    ErrorCode.EDIT_NOT_SENT: 503,
    ErrorCode.SHUTTING_DOWN: 503,
    ErrorCode.CLIENT_BUSY: 503,
}

# 未收录会话冲突的默认状态。
CONVERSATION_DEFAULT_STATUS = 409

HISTORY_ITEM_LIMIT = 300


class APIError(SyvrioError):
    """为 API 客户端提供稳定错误码的预期异常。"""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    @classmethod
    def from_conversation(cls, exc) -> APIError:
        # exc 是 infra.persistence.errors.ConversationError；shared 不允许引用
        # infra，故此处不标注形参类型，仅依赖其 code 属性与可读文本。
        return cls(
            exc.code, str(exc), CONVERSATION_STATUS.get(exc.code, CONVERSATION_DEFAULT_STATUS)
        )


def view_key(request) -> str:
    """读取并校验 x-syvrio-view 视图标识；request 由调用方按所在框架传入。"""
    key = request.headers.get("x-syvrio-view", "")
    if key:
        try:
            UUID(key)
        except ValueError as exc:
            raise APIError(ErrorCode.INVALID_VIEW, ErrorMessage.INVALID_CLIENT_VIEW, 422) from exc
    return key
