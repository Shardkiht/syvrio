"""会话 HTTP 路由所需的最小宿主与视图协议，避免模块反向依赖 entries 层。"""

from __future__ import annotations

from typing import Any, Protocol


class SessionRouteChannel(Protocol):
    def list_sessions(self, limit: int, *, archived: bool = False, offset: int = 0) -> Any: ...

    def history(
        self,
        session_id: str,
        limit: int,
        *,
        archived: bool = False,
        before_seq: int | None = None,
    ) -> Any: ...

    def tool_result(self, session_id: str, record_id: str, *, archived: bool = False) -> str: ...

    def edit_draft(self, session_id: str, message_id: str) -> Any: ...


class SessionRouteDirectory(Protocol):
    def channel(self, key: str) -> SessionRouteChannel: ...

    def disconnect(self, key: str) -> None: ...

    def rename(self, key: str, session_id: str, title: Any) -> None: ...


class SessionRouteHost(Protocol):
    directory: SessionRouteDirectory

    def validate_session_id(self, session_id: str) -> None: ...

    def deletion_preview(self, session_id: str) -> Any: ...

    def delete_session(self, session_id: str, confirmed: bool, pending_revision: str) -> Any: ...


class SessionViews(Protocol):
    def create_session(self, key: str) -> Any: ...

    def switch(
        self,
        key: str,
        session_id: str,
        include_history: bool = False,
        known_version: str | None = None,
    ) -> Any: ...

    def archive(self, session_id: str, archived: bool) -> Any: ...

    def versioned_history(self, key: str, session_id: str) -> tuple[str, Any]: ...
