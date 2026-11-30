"""Syvrio 共用的异常类型与错误码。

用户可触达路径中，Syvrio 主动抛出的异常均继承 SyvrioError。
同时保留原有基类，使现有的 except ValueError 和 except RuntimeError 等处理继续有效。
边界层捕获 SyvrioError，转换为用户可读消息。
其他异常由 except Exception 兜底，先记录原始错误，再转换为退出状态或错误响应。

ErrorCode 集中定义前后端共享的错误码，供业务层、会话层与 HTTP 边界共同引用，
避免错误码字符串散落各处。
"""

from __future__ import annotations


class SyvrioError(Exception):
    """Syvrio 在用户可达路径主动报告的失败所共用的基类。"""


class ErrorCode:
    """前后端共享的错误码常量。"""

    INVALID_REQUEST = "invalid_request"
    INVALID_VIEW = "invalid_view"
    INVALID_OPERATION = "invalid_operation"
    INVALID_IMPORT = "invalid_import"
    INVALID_UPDATE = "invalid_update"
    INVALID_TOPIC = "invalid_topic"
    INVALID_MEMORY = "invalid_memory"
    INVALID_DECISION = "invalid_decision"
    INVALID_QUERY = "invalid_query"
    INVALID_ACTION = "invalid_action"
    INVALID_SESSION_ID = "invalid_session_id"
    INVALID_UPLOAD = "invalid_upload"
    INVALID_COMMAND = "invalid_command"
    INVALID_TITLE = "invalid_title"
    EMPTY_MESSAGE = "empty_message"
    COMMAND_REQUIRED = "command_required"

    NOT_FOUND = "not_found"
    SESSION_NOT_FOUND = "session_not_found"
    ATTACHMENT_NOT_FOUND = "attachment_not_found"
    ATTACHMENT_UNAVAILABLE = "attachment_unavailable"
    TURN_NOT_FOUND = "turn_not_found"
    MEMORY_UNAVAILABLE = "memory_unavailable"
    UNKNOWN_PROVIDER = "unknown_provider"

    FORBIDDEN = "forbidden"
    UNTRUSTED_HOST = "untrusted_host"
    UNTRUSTED_ORIGIN = "untrusted_origin"

    CONFIRMATION_REQUIRED = "confirmation_required"
    CONFIRM_REQUIRED = "confirm_required"
    MEMORY_CHANGED = "memory_changed"
    MAINTENANCE_CHANGED = "maintenance_changed"
    SESSION_PROTECTED = "session_protected"
    PENDING_CHANGED = "pending_changed"
    STALE_MESSAGE = "stale_message"
    UPDATE_BUSY = "update_busy"
    UPDATE_UNMANAGED = "update_unmanaged"

    UPDATE_ERROR = "update_error"
    UPDATE_UNAVAILABLE = "update_unavailable"
    TURN_UNAVAILABLE = "turn_unavailable"
    BACKEND_UNAVAILABLE = "backend_unavailable"
    DELIVERY_ERROR = "delivery_error"
    EDIT_NOT_SENT = "edit_not_sent"
    CLIENT_BUSY = "client_busy"
    SHUTTING_DOWN = "shutting_down"

    SESSION_UNREADABLE = "session_unreadable"
    DELETE_FAILED = "delete_failed"
    INTERNAL_ERROR = "internal_error"

    DOWNLOAD_STORAGE_FULL = "download_storage_full"
    DOWNLOAD_STORAGE_ERROR = "download_storage_error"
    ARCHIVE_FAILED = "archive_failed"
    UPLOAD_TOO_LARGE = "upload_too_large"
    HTTP_ERROR = "http_error"

    BUSY = "busy"
    EDIT_CONFLICT = "edit_conflict"
    INACTIVE_TURN = "inactive_turn"
    INSERTION_UNAVAILABLE = "insertion_unavailable"
