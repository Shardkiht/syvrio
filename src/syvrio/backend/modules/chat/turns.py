"""应用层管理的回合标识、有序事件及跨客户端共享的回执。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import ExitStack
from itertools import count
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary

from syvrio.backend.infra.base.errors import ErrorCode, ErrorMessage
from syvrio.backend.modules.chat import ThinkingUpdate

from ...infra.persistence.attachments import AttachmentBatch
from ...infra.persistence.errors import ConversationError
from .models import (
    MessageAttachment,
    MessageEdit,
    TurnCallbacks,
    TurnEvent,
    TurnResult,
    UndoOutcome,
)

_TURN_IDS = count(1)
TOOL_PREFIX = "Calling tool: "
MODEL_PHASES = frozenset({"Waiting for model", "Generating final answer"})
LIVE_TOOL_CONTENT_LIMIT = 16384


def next_turn_id() -> int:
    return next(_TURN_IDS)


class ConversationTurn:
    def __init__(
        self,
        session_id: str | None,
        line: str,
        attachments: AttachmentBatch | None = None,
        *,
        turn_id: int | None = None,
        finished: threading.Event | None = None,
        saved_or_closed: threading.Event | None = None,
        undone: UndoOutcome | None = None,
        undo_claimed: bool = False,
        message_id: str | None = None,
        edit: MessageEdit | None = None,
        submission_id: str | None = None,
        edit_conflict: str | None = None,
        retry_turn_root: str | None = None,
    ) -> None:
        self.session_id = session_id
        self.line = line
        self.attachments = attachments
        self.turn_id = next_turn_id() if turn_id is None else turn_id
        self.finished = finished if finished is not None else threading.Event()
        self.saved_or_closed = saved_or_closed if saved_or_closed is not None else threading.Event()
        self.undone = undone
        self.undo_claimed = undo_claimed
        self._events: list[TurnEvent] = []
        self.message_id = message_id
        self.edit = edit
        self.submission_id = submission_id
        self.edit_conflict = edit_conflict
        self.retry_turn_root = retry_turn_root
        self.merged_turns: list[ConversationTurn] = []
        self._closed = False
        self._lock = threading.Lock()
        self._listeners: dict[asyncio.Event, asyncio.AbstractEventLoop] = {}

    def publish(self, event: TurnEvent | None) -> None:
        with self._lock:
            if event is None:
                self._closed = True
                self.saved_or_closed.set()
            else:
                self._events.append(event)
                if event.type == "message_saved" and self.message_id is None:
                    self.message_id = event.message_id
                    self.saved_or_closed.set()
            for signal, loop in self._listeners.items():
                try:
                    loop.call_soon_threadsafe(signal.set)
                except RuntimeError:
                    continue

    async def events(
        self, after: int = 0, heartbeat: float = 15
    ) -> AsyncIterator[TurnEvent | None]:
        """从游标处重放历史，然后继续提供实时事件和空闲心跳。"""
        loop = asyncio.get_running_loop()
        signal = asyncio.Event()
        with self._lock:
            self._listeners[signal] = loop
        try:
            while True:
                with self._lock:
                    signal.clear()
                    events = self._events[after:]
                    closed = self._closed
                for event in events:
                    yield event
                    after = event.seq
                if closed:
                    return
                try:
                    await asyncio.wait_for(signal.wait(), timeout=heartbeat)
                except TimeoutError:
                    yield None
        finally:
            with self._lock:
                self._listeners.pop(signal, None)

    def receipt(self) -> dict:
        return {
            "turn_id": self.turn_id,
            "session_id": self.session_id,
            "text": self.line,
            "message_id": self.message_id,
            **({"retry_turn_root": self.retry_turn_root} if self.retry_turn_root else {}),
            **({"submission_id": self.submission_id} if self.submission_id else {}),
            **({"has_attachments": True} if self.attachments else {}),
            **(
                {
                    "merged": [
                        {
                            "turn_id": extra.turn_id,
                            "text": extra.line,
                            "message_id": extra.message_id,
                            **(
                                {"submission_id": extra.submission_id}
                                if extra.submission_id
                                else {}
                            ),
                            **({"has_attachments": True} if extra.attachments else {}),
                        }
                        for extra in self.merged_turns
                    ]
                }
                if self.merged_turns
                else {}
            ),
        }


class TurnRegistry:
    """保留正在处理及近期完成的回执，供客户端重连。"""

    def __init__(self) -> None:
        self._instance = uuid4().hex
        self._delivery_locks: WeakValueDictionary[str, threading.Lock] = WeakValueDictionary()
        self._lock = threading.Lock()
        self._turns: OrderedDict[int, ConversationTurn] = OrderedDict()

    def remember(self, turn: ConversationTurn) -> None:
        with self._lock:
            self._turns[turn.turn_id] = turn
            completed = [key for key, item in self._turns.items() if item.finished.is_set()]
            for key in completed[:-8]:
                del self._turns[key]

    def get(self, turn_id: int, session_id: str | None) -> ConversationTurn | None:
        with self._lock:
            turn = self._turns.get(turn_id)
            return turn if turn and turn.session_id == session_id else None

    def replacement(self, session_id: str, edit: MessageEdit) -> ConversationTurn | None:
        with self._lock:
            for turn in reversed(self._turns.values()):
                previous = turn.edit
                if (
                    turn.session_id == session_id
                    and turn.message_id
                    and previous
                    and previous.owner == edit.owner
                    and previous.message_id == edit.message_id
                ):
                    return turn
            return None

    def _delivery_lock(self, submission_id: str):
        # 相同送达编号跨视图互斥；最后一个等待者退出后弱引用自动移除。
        with self._lock:
            lock = self._delivery_locks.get(submission_id)
            if lock is None:
                lock = self._delivery_locks[submission_id] = threading.Lock()
            return lock

    def _submitted_turn(
        self, submission_id: str, saved_turn_id: int | None
    ) -> ConversationTurn | None:
        with self._lock:
            if saved_turn_id is not None:
                return self._turns.get(saved_turn_id)
            return next(
                (turn for turn in self._turns.values() if turn.submission_id == submission_id), None
            )

    def submit_once(
        self,
        receipts: Any,
        submission_id: str,
        message: str,
        session_id: str | None,
        attachments: AttachmentBatch | None,
        submit: Callable[[], ConversationTurn],
    ) -> dict:
        if not re.fullmatch(r"[a-f0-9]{32}", submission_id):
            raise ConversationError(ErrorCode.INVALID_REQUEST, ErrorMessage.INVALID_SUBMISSION_ID)
        files = [(item.name, item.sha256) for item in attachments.files] if attachments else []
        payload = json.dumps([session_id, message.strip(), files], ensure_ascii=False).encode()
        signature = hashlib.sha256(payload).hexdigest()
        with self._delivery_lock(submission_id):
            stored = receipts.reserve(submission_id, signature, self._instance)
            if stored is not None:
                if stored.request_digest != signature:
                    raise ConversationError(
                        ErrorCode.SUBMISSION_CONFLICT,
                        ErrorMessage.THIS_DELIVERY_ID_BELONGS_TO_ANOTHER_MESSAGE,
                    )
                if stored.instance == self._instance:
                    if attachments:
                        attachments.discard()
                    turn = self._submitted_turn(submission_id, stored.turn_id)
                    if turn and (not turn.finished.is_set() or turn.message_id is not None):
                        return turn.receipt()
                if stored.turn_id is not None:
                    # 旧进程的编号不能查本进程的回合，只能指向已确认的历史。
                    if stored.instance != self._instance and attachments:
                        attachments.discard()
                    return {
                        "session_id": stored.session_id,
                        "submission_id": submission_id,
                        "turn_id": stored.turn_id,
                        "text": message,
                        "history_only": True,
                    }
                raise ConversationError(
                    ErrorCode.DELIVERY_UNKNOWN,
                    ErrorMessage.DELIVERY_COULD_NOT_BE_CONFIRMED_CHECK_THE_CONVERSATION_BEFORE_SENDING,
                )

            # 分发前先预留，以免回执丢失后重复启动同一回合。
            try:
                turn = submit()
            except ConversationError:
                receipts.release(submission_id)
                raise
            except BaseException:
                # 预占后发生存储/运行时异常时释放未投递回执，避免永久停在 DELIVERY_UNKNOWN。
                receipts.release(submission_id)
                raise
            return turn.receipt()

    def submit_batch_once(
        self,
        receipts: Any,
        items: list[tuple[str, str, AttachmentBatch | None]],
        session_id: str | None,
        submit: Callable[
            [list[tuple[str, str, AttachmentBatch | None]]],
            tuple[str, ConversationTurn | None, list[ConversationTurn]],
        ],
        resolve_existing: Callable[[list[ConversationTurn]], tuple[str, ConversationTurn | None]]
        | None = None,
    ) -> dict[str, Any]:
        if not items:
            raise ConversationError(ErrorCode.INVALID_REQUEST, ErrorMessage.MESSAGE_CANNOT_BE_EMPTY)
        seen_ids: set[str] = set()
        prepared: list[tuple[str, str, AttachmentBatch | None, str]] = []
        for submission_id, message, attachments in items:
            if not re.fullmatch(r"[a-f0-9]{32}", submission_id) or submission_id in seen_ids:
                raise ConversationError(
                    ErrorCode.INVALID_REQUEST, ErrorMessage.INVALID_SUBMISSION_ID
                )
            seen_ids.add(submission_id)
            files = [(item.name, item.sha256) for item in attachments.files] if attachments else []
            payload = json.dumps([session_id, message.strip(), files], ensure_ascii=False).encode()
            signature = hashlib.sha256(payload).hexdigest()
            prepared.append((submission_id, message, attachments, signature))

        with ExitStack() as stack:
            for sid in sorted(seen_ids):
                stack.enter_context(self._delivery_lock(sid))
            reserved_ids: list[str] = []
            fresh: list[tuple[str, str, AttachmentBatch | None]] = []
            resolved: dict[str, dict[str, Any]] = {}
            existing_turns: list[ConversationTurn] = []
            try:
                for submission_id, message, attachments, signature in prepared:
                    stored = receipts.reserve(submission_id, signature, self._instance)
                    if stored is not None:
                        if stored.request_digest != signature:
                            raise ConversationError(
                                ErrorCode.SUBMISSION_CONFLICT,
                                ErrorMessage.THIS_DELIVERY_ID_BELONGS_TO_ANOTHER_MESSAGE,
                            )
                        if stored.instance == self._instance:
                            if attachments:
                                attachments.discard()
                            turn = self._submitted_turn(submission_id, stored.turn_id)
                            if turn and (not turn.finished.is_set() or turn.message_id is not None):
                                resolved[submission_id] = turn.receipt()
                                existing_turns.append(turn)
                                continue
                        if stored.turn_id is not None:
                            if stored.instance != self._instance and attachments:
                                attachments.discard()
                            resolved[submission_id] = {
                                "session_id": stored.session_id,
                                "submission_id": submission_id,
                                "turn_id": stored.turn_id,
                                "text": message,
                                "history_only": True,
                            }
                            continue
                        raise ConversationError(
                            ErrorCode.DELIVERY_UNKNOWN,
                            ErrorMessage.DELIVERY_COULD_NOT_BE_CONFIRMED_CHECK_THE_CONVERSATION_BEFORE_SENDING,
                        )
                    reserved_ids.append(submission_id)
                    fresh.append((submission_id, message, attachments))

                status = "history_only"
                active_turn: ConversationTurn | None = None
                if fresh:
                    status, active_turn, created_turns = submit(fresh)
                    for turn in created_turns:
                        if turn.submission_id is not None:
                            receipt = turn.receipt()
                            if status == "queued":
                                receipt["status"] = "queued"
                            elif active_turn is not None:
                                receipt["status"] = "started"
                            resolved[turn.submission_id] = receipt
                elif existing_turns and resolve_existing is not None:
                    status, active_turn = resolve_existing(existing_turns)
            except Exception:
                for sid in reserved_ids:
                    receipts.release(sid)
                raise

        ordered_receipts = [resolved[sid] for sid, _, _, _ in prepared]
        resolved_session = (
            active_turn.session_id
            if active_turn is not None
            else next(
                (r.get("session_id") for r in ordered_receipts if r.get("session_id")),
                session_id,
            )
        )
        active_receipt: dict[str, Any] | None = None
        if active_turn is not None:
            active_receipt = active_turn.receipt()
            active_receipt["status"] = "started"
        return {
            "status": status,
            "session_id": resolved_session,
            "active": active_receipt,
            "receipts": ordered_receipts,
        }


class TurnEvents:
    """在工作线程中将 TurnCallbacks 转换为有序的对话事件。

    每次请求模型时推进 phase，防止不同工具轮次的思考内容合并。
    按调用顺序配对工具开始与结果事件，并行的一批调用也遵循该顺序。
    """

    def __init__(self, turn: ConversationTurn) -> None:
        self._turn = turn
        self._seq = 0
        self._phase = 0
        self._session_id = turn.session_id
        self._pending_tools: list[str] = []
        # 结果按 _pending_tools 的顺序配对，运行时先报告结果与结构化正文，
        # 紧接着发送该调用对应的事件摘要文本。
        self._pending_results: list[tuple[bool, str | None]] = []

    def send(self, event_type: str, **fields: Any) -> None:
        self._seq += 1
        payload: dict[str, Any] = {
            "seq": self._seq,
            "type": event_type,
            "turn_id": self._turn.turn_id,
            "session_id": self._session_id,
        }
        payload.update(fields)
        self._turn.publish(TurnEvent(**payload))

    @property
    def session_id(self) -> str | None:
        return self._session_id

    def start(self) -> None:
        self.send("start")

    def on_session(self, session_id: str) -> None:
        # 第一条消息创建会话，后续事件帧携带其真实 ID。
        self._session_id = session_id

    def on_user_message(self, message_id: str) -> None:
        batch = self._turn.attachments
        files = (
            [MessageAttachment.model_validate(item, from_attributes=True) for item in batch.files]
            if batch
            else None
        )
        self.send(
            "message_saved",
            message_id=message_id,
            attachments=files,
            **({"submission_id": self._turn.submission_id} if self._turn.submission_id else {}),
        )

    def callbacks(self) -> TurnCallbacks:
        return TurnCallbacks(
            on_event=self.on_event,
            on_delta=self.on_delta,
            on_progress=self.on_progress,
            on_thinking=self.on_thinking,
            on_tool=self.on_tool,
            on_compaction=lambda phase: self.send("compaction", text=phase),
            on_session=lambda session: self.on_session(session.id),
            on_user_message=self.on_user_message,
            on_inserted=self.on_inserted,
        )

    def on_inserted(
        self,
        message_id: str,
        content: str,
        attachments: list[MessageAttachment] | None = None,
        submission_id: str | None = None,
    ) -> None:
        self.send(
            "message_inserted",
            message_id=message_id,
            text=content,
            **({"attachments": attachments} if attachments else {}),
            **({"submission_id": submission_id} if submission_id else {}),
        )

    def on_progress(self, text: str) -> None:
        if text.startswith(TOOL_PREFIX):
            name = text[len(TOOL_PREFIX) :].strip() or "tool"
            self._pending_tools.append(name)
            self.send("tool_start", name=name)
            return
        self._flush_tools()
        if text in MODEL_PHASES:
            self._phase += 1
        self.send("progress", text=text)

    def on_tool(self, ok: bool, content: str | None = None) -> None:
        inline = content if content and len(content) <= LIVE_TOOL_CONTENT_LIMIT else None
        self._pending_results.append((ok, inline))

    def on_event(self, text: str) -> None:
        if self._pending_tools:
            name = self._pending_tools.pop(0)
            if self._pending_results:
                ok, content = self._pending_results.pop(0)
            else:
                ok, content = None, None
            self.send("tool_end", name=name, text=text, ok=ok, content=content)
            return
        self.send("event", text=text)

    def on_delta(self, delta: str) -> None:
        self._flush_tools()
        if delta:
            self.send("content_delta", text=delta)

    def on_thinking(self, update: ThinkingUpdate) -> None:
        self._flush_tools()
        if update.record_id is not None:
            self.send("reasoning_end", text=update.text, seconds=update.seconds, phase=self._phase)
        elif update.text:
            self.send("reasoning_delta", text=update.text, phase=self._phase)

    def _flush_tools(self) -> None:
        while self._pending_tools:
            self.send("tool_end", name=self._pending_tools.pop(0))
        # 剩余结果对应未发出文本的调用，应丢弃，避免下一次调用继承错误的状态。
        self._pending_results.clear()

    def finish(self, event_type: str, **fields: Any) -> None:
        self._flush_tools()
        self.send(event_type, **fields)

    def finish_result(self, result: TurnResult) -> None:
        if self._turn.undone is not None:
            self.finish("cancelled", session_id=result.session_id or self.session_id)
        elif result.status == "ok":
            reply = result.reply
            self.finish(
                "done",
                text=result.content,
                session_id=result.session_id or self.session_id,
                steps=reply.steps if reply else 0,
                estimated_tokens=reply.estimated_tokens if reply else 0,
            )
        elif result.status in ("cancelled", "undo"):
            self.finish("cancelled", session_id=result.session_id or self.session_id)
        else:
            self.finish(
                "failed",
                session_id=result.session_id or self.session_id,
                message=result.error or "Request failed",
                code=result.error_code or "request_failed",
            )

    def close(self) -> None:
        self._turn.publish(None)
