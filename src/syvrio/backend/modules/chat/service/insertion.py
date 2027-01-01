"""界面在当前模型回合中转交的可选用户补充。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock

from syvrio.backend.modules.chat.models import InsertionRequest


class TurnInsertion:
    def __init__(self) -> None:
        self._lock = Lock()
        self._accepting = False
        self._pending: list[InsertionRequest] = []

    @contextmanager
    def accepting(self) -> Iterator[None]:
        """覆盖模型生成和工具批次执行期间，允许按顺序暂存多条补充消息。"""
        with self._lock:
            self._accepting = True
        try:
            yield
        finally:
            with self._lock:
                self._accepting = False

    def offer(self, text: str, *, queued_turn_id: int | None = None) -> InsertionRequest | None:
        with self._lock:
            if not self._accepting:
                return None
            request = InsertionRequest(text, queued_turn_id=queued_turn_id)
            self._pending.append(request)
            return request

    def take_pending(self) -> list[InsertionRequest]:
        """原子取出并清空当前已暂存的全部补充请求（保持到达顺序）。"""
        with self._lock:
            items = list(self._pending)
            self._pending.clear()
            return items

    @property
    def pending(self) -> InsertionRequest | None:
        with self._lock:
            return self._pending[0] if self._pending else None

    def withdraw(self, request: InsertionRequest) -> bool:
        with self._lock:
            try:
                self._pending.remove(request)
            except ValueError:
                return False
        request.applied = False
        request.finished.set()
        return True

    def settle(self, *, applied: bool = False) -> None:
        with self._lock:
            items = list(self._pending)
            self._pending.clear()
        for item in items:
            item.applied = applied
            item.finished.set()
