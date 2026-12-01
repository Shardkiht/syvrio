from __future__ import annotations

from ...infrastructure.errors import ErrorCode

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
