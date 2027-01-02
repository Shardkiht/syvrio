"""聊天、会话生命周期、FIFO 与撤销状态机（纯 Python，不依赖 Textual）。"""

from __future__ import annotations

from collections.abc import Iterable
from threading import Event, Lock, RLock
from typing import Callable

from syvrio.backend.infra.base.errors import ErrorCode, ErrorMessage
from syvrio.backend.modules.chat import (
    AgentRuntime,
    CompactionPhase,
    ContextManager,
    InsertionRequest,
    TurnInsertion,
    TurnSettings,
)
from syvrio.backend.modules.memory import PendingItem, TurnUndoError, rename_session
from syvrio.backend.modules.sessions import Session, SessionGateway

from ...infra.llm import ChatModelError, GenerationCancelled
from ...infra.observability.diagnostics import record_event
from ...infra.persistence import new_attempt_id
from ...infra.persistence.attachments import AttachmentBatch
from ...infra.persistence.errors import ConversationError, SessionProtectedError
from ...infra.persistence.settings import delete_setting, read_setting, write_setting
from ...infra.security.secrets import redact_secrets
from .models import (
    ContextLimits,
    ExtraTurnInput,
    QueuedItem,
    QueueSnapshot,
    Submission,
    SwitchResult,
    TurnCallbacks,
    TurnResult,
    UndoOutcome,
)
from .scheduling import ConversationScheduler
from .service.turn_undo import previous_retry_attempt, restore_retry_attempt
from .turns import ConversationTurn, TurnRegistry

QueuedLine = ConversationTurn
QUEUE_SETTING_KEY = "chat.queue"
_QUEUE_PERSIST_LOCK = Lock()


def _normalize_persisted_queues(raw: object) -> dict[str, list[str]]:
    """统一解析持久化队列，向后兼容旧版扁平列表格式并按 session_id 分组。"""
    queues: dict[str, list[str]] = {}
    if isinstance(raw, dict):
        for sid, lines in raw.items():
            if not isinstance(sid, str) or not sid or not isinstance(lines, list):
                continue
            cleaned = [line for line in lines if isinstance(line, str) and line.strip()]
            if cleaned:
                queues[sid] = cleaned
    elif isinstance(raw, list):
        for row in raw:
            if not isinstance(row, dict):
                continue
            sid = row.get("session_id")
            line = row.get("line")
            if isinstance(sid, str) and sid and isinstance(line, str) and line.strip():
                queues.setdefault(sid, []).append(line)
    return queues


SAFE_COMMANDS = frozenset(
    {
        "/new",
        "/sessions",
        "/exit",
        "/quit",
        "/help",
        "/model",
        "/status",
        "/topics",
        "/summary",
        "/pending",
        "/backup",
        "/think",
        "/context",
        "/setup",
        "/rename",
        "/import",
        "/inferences",
        "/profile",
        "/dream",
    }
)


class ConversationUseCases:
    """独立于客户端管理单个对话的等待队列与当前回合。"""

    def __init__(
        self,
        runtime: AgentRuntime,
        sessions: SessionGateway,
        *,
        registry: TurnRegistry | None = None,
        settings_lock: RLock | None = None,
        background_job: Callable[[str], str | None] | None = None,
    ) -> None:
        self.runtime = runtime
        self.sessions = sessions
        self._background_job = background_job
        self._lock = RLock()
        self._ask_user_message_id: str | None = None
        self.active_turn: ConversationTurn | None = None
        self._cancel: Event | None = None
        self._turn_settings: TurnSettings | None = None
        self._insertion: TurnInsertion | None = None
        self._undo_requested = False
        self._undo_target_session_id: str | None = None
        self._undo_target_message_id: str | None = None
        self._undo_expected_message_id: str | None = None
        self._queue: list[QueuedLine] = []
        self._paused = False
        self.scheduling = ConversationScheduler(self, self._lock, registry, settings_lock)

    # ---------- 状态查询 ----------

    @property
    def ask_active(self) -> bool:
        return self.active_turn is not None

    @property
    def active_turn_id(self) -> int | None:
        turn = self.active_turn
        return turn.turn_id if turn else None

    @property
    def ask_in_flight(self) -> str | None:
        turn = self.active_turn
        return turn.session_id if turn else None

    @property
    def ask_user_message_id(self) -> str | None:
        return self._ask_user_message_id

    @property
    def cancel_event(self) -> Event | None:
        return self._cancel

    @property
    def undo_requested(self) -> bool:
        return self._undo_requested

    @property
    def has_session(self) -> bool:
        return self.runtime.has_session

    @property
    def current(self) -> Session:
        return self.runtime.current

    @property
    def current_id(self) -> str | None:
        return self.runtime.session_id

    @property
    def model_label(self) -> str:
        return self.runtime.model_label

    def queue_snapshot(self) -> QueueSnapshot:
        with self._lock:
            return QueueSnapshot(
                tuple(
                    QueuedItem(item.session_id, item.line, index)
                    for index, item in enumerate(self._queue)
                ),
                self.queue_paused_after_undo,
            )

    @property
    def has_queued(self) -> bool:
        return bool(self._queue)

    @property
    def queue_paused_after_undo(self) -> bool:
        return self._paused

    def queued_receipts(self) -> list[dict]:
        with self._lock:
            return [turn.receipt() for turn in self._queue]

    # ---------- 提交路由 ----------

    def submit_during_ask(
        self, line: str, attachments: AttachmentBatch | None = None
    ) -> Submission:
        command = line.split(" ", 1)[0].lower() if line.startswith("/") else ""
        if command == "/undo":
            return self.request_undo()
        if line.startswith("/") and command in SAFE_COMMANDS:
            return Submission("command")
        if not self.runtime.has_session:
            self.runtime.ensure_session()
        session_id = self.current_id
        item = QueuedLine(session_id=session_id, line=line, attachments=attachments)
        return Submission(
            "queued",
            session_id=session_id,
            item=self.enqueue_turn(item),
        )

    def enqueue(self, session_id: str, line: str) -> QueuedItem:
        return self.enqueue_turn(QueuedLine(session_id, line))

    def _queue_paths(self):
        service = getattr(self.runtime, "service", None)
        return getattr(service, "paths", None)

    def _update_persisted_queues(self, updates: dict[str, list[str]]) -> None:
        """按 session_id 增量更新/删除 chat.queue，串行读写避免多通道互踩。"""
        if not updates:
            return
        paths = self._queue_paths()
        if paths is None:
            return
        try:
            with _QUEUE_PERSIST_LOCK:
                current = _normalize_persisted_queues(read_setting(paths, QUEUE_SETTING_KEY))
                for sid, lines in updates.items():
                    cleaned = [line for line in lines if isinstance(line, str) and line.strip()]
                    if cleaned:
                        current[sid] = cleaned
                    else:
                        current.pop(sid, None)
                if current:
                    write_setting(paths, QUEUE_SETTING_KEY, current)
                else:
                    delete_setting(paths, QUEUE_SETTING_KEY)
        except Exception as exc:  # noqa: BLE001 - 持久化失败不阻断当前会话队列
            record_event("queue.persist_failed", exc)

    def _persist_queue(self, session_ids: Iterable[str | None] = ()) -> None:
        grouped: dict[str, list[str]] = {}
        for sid in session_ids:
            if isinstance(sid, str) and sid:
                grouped[sid] = []
        for turn in self._queue:
            if isinstance(turn.session_id, str) and turn.session_id and turn.line.strip():
                grouped.setdefault(turn.session_id, []).append(turn.line)
        if not grouped and isinstance(self.current_id, str) and self.current_id:
            grouped[self.current_id] = []
        self._update_persisted_queues(grouped)

    def clear_persisted_queue(self, session_id: str) -> None:
        """移除指定会话在磁盘上残留的持久化队列键。"""
        if isinstance(session_id, str) and session_id:
            self._update_persisted_queues({session_id: []})

    def queue_items(self) -> list[ConversationTurn]:
        with self._lock:
            return list(self._queue)

    def next_queued_session_id(self) -> str | None:
        with self._lock:
            return self._queue[0].session_id if self._queue else None

    def drain_queue(self) -> list[ConversationTurn]:
        """仅排空内存队列而不覆盖磁盘持久化，供停机阶段统一聚合落盘。"""
        with self._lock:
            items = list(self._queue)
            self._queue.clear()
            self._paused = False
            return items

    def requeue_front(self, turns: list[ConversationTurn]) -> None:
        """将未启动的批次退回队首并暂停队列，避免错绑会话被静默丢弃。"""
        if not turns:
            return
        with self._lock:
            self._queue = [*turns, *self._queue]
            self._paused = True
            self._persist_queue(turn.session_id for turn in turns)

    def preserve_queues(self, queues: dict[str, list[str]]) -> None:
        """正常停机时按 session_id 一次性落盘全部剩余排队消息。"""
        paths = self._queue_paths()
        if paths is None:
            return
        cleaned: dict[str, list[str]] = {}
        for sid, lines in queues.items():
            if not isinstance(sid, str) or not sid:
                continue
            kept = [line for line in lines if isinstance(line, str) and line.strip()]
            if kept:
                cleaned[sid] = kept
        try:
            with _QUEUE_PERSIST_LOCK:
                if cleaned:
                    write_setting(paths, QUEUE_SETTING_KEY, cleaned)
                else:
                    delete_setting(paths, QUEUE_SETTING_KEY)
        except Exception as exc:  # noqa: BLE001 - 持久化失败不阻断停机流程
            record_event("queue.persist_failed", exc)

    def preserve_queue(self, items: list[tuple[str | None, str]]) -> None:
        """正常停机时把未处理的排队消息留在磁盘，下次启动恢复为暂停队列。"""
        grouped: dict[str, list[str]] = {}
        for sid, line in items:
            if isinstance(sid, str) and sid and isinstance(line, str) and line.strip():
                grouped.setdefault(sid, []).append(line)
        self.preserve_queues(grouped)

    def persist_shutdown_queue(self, items: list[tuple[str, str]]) -> None:
        """单通道停机时按 session_id 增量更新持久化队列，不抹掉其他会话。"""
        grouped: dict[str, list[str]] = {}
        if isinstance(self.current_id, str) and self.current_id:
            grouped[self.current_id] = []
        for sid, line in items:
            if isinstance(sid, str) and sid and isinstance(line, str) and line.strip():
                grouped.setdefault(sid, []).append(line)
        if grouped:
            self._update_persisted_queues(grouped)

    def read_persisted_queues(self) -> dict[str, list[str]]:
        """读取并按 session_id 分组持久化排队文本，自动清理已不存在会话的残留项。"""
        paths = self._queue_paths()
        if paths is None:
            return {}
        try:
            with _QUEUE_PERSIST_LOCK:
                raw = read_setting(paths, QUEUE_SETTING_KEY)
        except Exception as exc:  # noqa: BLE001 - 损坏的队列设置不影响启动
            record_event("queue.persist_failed", exc)
            return {}
        grouped = _normalize_persisted_queues(raw)
        valid: dict[str, list[str]] = {}
        dropped = False
        for sid, lines in grouped.items():
            try:
                if not self.sessions.exists(sid):
                    dropped = True
                    continue
            except Exception:  # noqa: BLE001 - 无法核验时保留排队文本
                pass
            valid[sid] = lines
        if dropped or (raw is not None and not valid):
            self.preserve_queues(valid)
        return valid

    def restore_session_queue(self, session_id: str, lines: list[str]) -> int:
        """将指定会话的持久化排队文本加载到当前通道的暂停队列并登记回合。"""
        cleaned = [line for line in lines if isinstance(line, str) and line.strip()]
        if not session_id or not cleaned:
            return 0
        with self._lock:
            known = {(turn.session_id, turn.line) for turn in self._queue}
            added = 0
            for line in cleaned:
                if (session_id, line) in known:
                    continue
                turn = ConversationTurn(session_id, line)
                self.scheduling.registry.remember(turn)
                self._queue.append(turn)
                added += 1
            if added:
                self._paused = True
            return added

    def restore_queue(self, session_id: str | None = None) -> int:
        """启动时恢复持久化的排队文本为暂停队列，等待用户继续或移除。"""
        persisted = self.read_persisted_queues()
        if not persisted:
            return 0
        target = session_id if session_id is not None else self.current_id
        if target is not None:
            return self.restore_session_queue(target, persisted.get(target, []))
        added = 0
        for sid, lines in persisted.items():
            added += self.restore_session_queue(sid, lines)
        return added

    def enqueue_turn(self, turn: ConversationTurn, *, persist: bool = True) -> QueuedItem:
        with self._lock:
            self._queue.append(turn)
            if persist:
                self._persist_queue((turn.session_id,))
            return QueuedItem(turn.session_id, turn.line, len(self._queue) - 1)

    def enqueue_turns(self, turns: list[ConversationTurn]) -> None:
        """批量入队并只在循环结束后持久化一次，避免重复刷盘。"""
        if not turns:
            return
        with self._lock:
            self._queue.extend(turns)
            self._persist_queue(turn.session_id for turn in turns)

    def _pop_queued(self, index: int, *, persist: bool = True) -> QueuedLine:
        item = self._queue.pop(index)
        if not self._queue:
            self._paused = False
        if persist:
            self._persist_queue((item.session_id,))
        return item

    def find_queued(self, turn_id: int) -> ConversationTurn:
        with self._lock:
            for turn in self._queue:
                if turn.turn_id == turn_id:
                    return turn
        raise ConversationError(
            ErrorCode.INACTIVE_TURN, ErrorMessage.THIS_MESSAGE_IS_NO_LONGER_QUEUED
        )

    def update_queued(self, turn_id: int, text: str) -> dict:
        cleaned = text.strip()
        if not cleaned or cleaned.startswith("/"):
            raise ConversationError(
                ErrorCode.INVALID_REQUEST,
                ErrorMessage.QUEUED_MESSAGES_MUST_BE_NON_EMPTY_PLAIN_TEXT,
            )
        with self._lock:
            for turn in self._queue:
                if turn.turn_id == turn_id:
                    turn.line = cleaned
                    self._persist_queue((turn.session_id,))
                    return turn.receipt()
        raise ConversationError(
            ErrorCode.INACTIVE_TURN, ErrorMessage.THIS_MESSAGE_IS_NO_LONGER_QUEUED
        )

    def remove_queued(self, turn_id: int) -> ConversationTurn:
        with self._lock:
            for index, turn in enumerate(self._queue):
                if turn.turn_id == turn_id:
                    return self._pop_queued(index)
        raise ConversationError(
            ErrorCode.INACTIVE_TURN, ErrorMessage.THIS_MESSAGE_IS_NO_LONGER_QUEUED
        )

    def take_next(self) -> QueuedLine | None:
        with self._lock:
            return self._pop_queued(0) if self._queue else None

    def take_next_batch(self) -> list[QueuedLine]:
        """取出下一批可同回合一起发送的排队消息（同一会话、非斜杠命令，保留各自独立气泡与附件）。"""
        with self._lock:
            if not self._queue:
                return []
            first = self._pop_queued(0, persist=False)
            batch = [first]
            if not first.line.strip().startswith("/"):
                while self._queue:
                    nxt = self._queue[0]
                    if nxt.session_id != first.session_id or nxt.line.strip().startswith("/"):
                        break
                    batch.append(self._pop_queued(0, persist=False))
            self._persist_queue(turn.session_id for turn in batch)
            return batch

    def pause_after_undo(self, restored: bool) -> None:
        with self._lock:
            self._paused = restored and self.has_queued

    def resume_after_undo(self) -> None:
        self.pause_after_undo(False)

    @staticmethod
    def _is_undo(line: str) -> bool:
        text = line.strip()
        return text.startswith("/") and text.split(" ", 1)[0].lower() == "/undo"

    # ---------- 请求生命周期 ----------

    def request_cancel(self) -> bool:
        with self._lock:
            if not self.ask_active or self._cancel is None:
                return False
            self._cancel.set()
            return True

    def begin_turn(
        self,
        session_id: str | None = None,
        *,
        turn: ConversationTurn | None = None,
        turn_id: int | None = None,
    ) -> Event:
        token = Event()
        with self._lock:
            self._turn_settings = self.runtime.turn_settings()
            if turn is None:
                turn = (
                    ConversationTurn(session_id, "")
                    if turn_id is None
                    else ConversationTurn(session_id, "", turn_id=turn_id)
                )
            self.active_turn = turn
            self._cancel = token
            self._insertion = TurnInsertion()
            self._ask_user_message_id = None
            self._undo_requested = False
            self._undo_expected_message_id = None
            self._undo_target_session_id = None
            self._undo_target_message_id = None
        return token

    def insert_message(self, turn_id: int, text: str) -> InsertionRequest | None:
        text = text.strip()
        if not text or text.startswith("/"):
            return None
        with self._lock:
            if (
                self.active_turn_id != turn_id
                or self._insertion is None
                or self._cancel is None
                or self._cancel.is_set()
            ):
                return None
            return self._insertion.offer(text)

    def withdraw_insertion(self, request: InsertionRequest) -> bool:
        with self._lock:
            insertion = self._insertion
            return insertion.withdraw(request) if insertion is not None else False

    def _requeue_cancelled_insertions(
        self, insertion: TurnInsertion, session_id: str | None
    ) -> None:
        """用户停止当前回合时，把尚未注入的插队消息按序退回队列并暂停队列，不丢失也不抢跑。"""
        pending_items = insertion.take_pending()
        with self._lock:
            target_sid = session_id or self.current_id
            direct_turns: list[ConversationTurn] = []
            if target_sid and pending_items:
                for item in pending_items:
                    if item.queued_turn_id is None:
                        turn = ConversationTurn(target_sid, item.text)
                        self.scheduling.registry.remember(turn)
                        direct_turns.append(turn)
                if direct_turns:
                    self._queue = [*direct_turns, *self._queue]
            if self.has_queued:
                self._paused = True
            if direct_turns and not self.scheduling._closed:
                self._persist_queue((target_sid,))
        for item in pending_items:
            item.applied = False
            item.requeued = True
            item.finished.set()

    def bind_session(self, session: Session) -> None:
        with self._lock:
            if self.active_turn and self.active_turn.session_id is None:
                self.active_turn.session_id = session.id

    def bind_user_message(self, message_id: str) -> None:
        with self._lock:
            if self.ask_active:
                self._ask_user_message_id = message_id

    def request_undo(self, expected_message_id: str | None = None) -> Submission:
        with self._lock:
            if not self.ask_active:
                return Submission("undo_now")
            if expected_message_id is not None and expected_message_id != self._ask_user_message_id:
                raise TurnUndoError(
                    ErrorMessage.THIS_MESSAGE_IS_NO_LONGER_THE_LATEST_REFRESH_THE_CONVERSATION
                )
            if self._undo_requested:
                return Submission("undo_busy", message="Undo already in progress.")
            self._undo_requested = True
            self._undo_target_session_id = self.ask_in_flight
            self._undo_target_message_id = self._ask_user_message_id
            self._undo_expected_message_id = expected_message_id
            if self._cancel is not None:
                self._cancel.set()
            removed_sids = {item.session_id for item in self._queue if self._is_undo(item.line)}
            kept = [item for item in self._queue if not self._is_undo(item.line)]
            total = len(self._queue) - len(kept)
            self._queue = kept
            if not kept:
                self._paused = False
            if total:
                self._persist_queue(removed_sids)
        message = "Stopping generation and undoing this turn…"
        if total:
            message += f" Discarded {total} queued /undo."
        return Submission("undo", message=message)

    def run_turn(
        self,
        line: str,
        callbacks: TurnCallbacks,
        cancel: Event,
        session_id: str | None = None,
        attachments: AttachmentBatch | None = None,
        *,
        replace_message_id: str | None = None,
        retry_turn_root: str | None = None,
        submission_id: str | None = None,
        extra_inputs: list[ExtraTurnInput] | None = None,
    ) -> TurnResult:
        attempt_id = new_attempt_id()
        bound = {
            "session_id": session_id,
            "user_message_id": None,
            "turn_root": retry_turn_root,
        }

        def on_session(opened: Session) -> None:
            nonlocal session
            session = opened
            bound["session_id"] = session.id
            self.bind_session(session)
            if callbacks.on_session is not None:
                callbacks.on_session(session)

        def on_user_message(message_id: str) -> None:
            bound["user_message_id"] = message_id
            if bound["turn_root"] is None:
                bound["turn_root"] = message_id
            self.bind_user_message(message_id)
            if callbacks.on_user_message is not None:
                callbacks.on_user_message(message_id)

        def on_inserted(
            message_id: str,
            text: str,
            attachments=None,
            submission_id: str | None = None,
        ) -> None:
            bound["user_message_id"] = message_id
            self.bind_user_message(message_id)
            if callbacks.on_inserted is not None:
                insert_kwargs: dict[str, object] = {}
                if attachments:
                    insert_kwargs["attachments"] = attachments
                if submission_id:
                    insert_kwargs["submission_id"] = submission_id
                if insert_kwargs:
                    try:
                        callbacks.on_inserted(message_id, text, **insert_kwargs)
                        return
                    except TypeError:
                        if "attachments" in insert_kwargs:
                            try:
                                callbacks.on_inserted(
                                    message_id, text, attachments=insert_kwargs["attachments"]
                                )
                                return
                            except TypeError:
                                pass
                callbacks.on_inserted(message_id, text)

        session = None
        status = "ok"
        error_code = ""
        reply = None
        content = ""
        error = None
        exception = None
        with self._lock:
            turn_id = self.active_turn_id
            insertion = self._insertion
            settings = self._turn_settings
        if turn_id is None:
            record_event("turn.unbound", RuntimeError(ErrorMessage.RUN_TURN_WITHOUT_BEGIN_TURN))
            return TurnResult(status="failed", error="No active turn", turn_id=None)
        retry_session_id = session_id or self.current_id
        previous_attempt_id = (
            previous_retry_attempt(self.sessions, retry_session_id, retry_turn_root)
            if retry_turn_root is not None and retry_session_id
            else None
        )
        try:
            if session_id and self.current_id != session_id:
                # 后台任务执行时从磁盘新鲜加载，不跨切换复用内存对象（对象会过期）。
                session = self.sessions.load(session_id)
            reply = self.runtime.ask(
                line,
                session=session,
                turn_settings=settings,
                **({"attachments": attachments} if attachments else {}),
                **(
                    {"replace_message_id": replace_message_id}
                    if replace_message_id is not None
                    else {}
                ),
                **({"retry_turn_root": retry_turn_root} if retry_turn_root is not None else {}),
                attempt_id=attempt_id,
                **({"delivery": (submission_id, turn_id)} if submission_id is not None else {}),
                **({"extra_inputs": extra_inputs} if extra_inputs else {}),
                on_session=on_session,
                on_user_message=on_user_message,
                on_event=callbacks.on_event,
                on_delta=callbacks.on_delta,
                on_thinking=callbacks.on_thinking,
                on_progress=callbacks.on_progress,
                on_tool=callbacks.on_tool,
                on_compaction=callbacks.on_compaction,
                cancel=cancel,
                insertion=insertion,
                on_inserted=on_inserted,
            )
            content = reply.content
        except GenerationCancelled:
            status = "cancelled"
        except ChatModelError as exc:
            status = "failed"
            error = redact_secrets(str(exc))[:2000] or "The model request failed."
            error_code = getattr(exc, "code", "") or "llm_failed"
            exception = exc
            record_event("chat.failed", exc)
        except Exception as exc:
            status = "failed"
            error = "The request failed unexpectedly. Check diagnostics and try again."
            error_code = "request_failed"
            exception = exc
            record_event("chat.failed", exc)
        finally:
            if insertion is not None:
                if status == "cancelled":
                    self._requeue_cancelled_insertions(insertion, bound["session_id"])
                else:
                    insertion.settle()

        if status == "failed" and session is not None and bound["user_message_id"]:
            try:
                mid = bound["user_message_id"]
                root_id = bound["turn_root"] or mid
                self.sessions.append(
                    session,
                    {
                        "type": "turn_failed",
                        "id": f"failure-{attempt_id}",
                        "message_id": mid,
                        "turn_root": root_id,
                        "attempt_id": attempt_id,
                        "content": error or "Request failed.",
                        "code": error_code or "request_failed",
                    },
                )
            except OSError as exc:
                record_event("chat.history_write_failed", exc)

        if (
            retry_turn_root is not None
            and previous_attempt_id is not None
            and bound["session_id"] is not None
            and status in ("cancelled", "failed")
        ):
            try:
                restore_retry_attempt(
                    self.runtime.service,
                    self.sessions,
                    session,
                    bound["session_id"],
                    bound["turn_root"] or retry_turn_root,
                    attempt_id,
                    previous_attempt_id,
                )
            except (KeyError, OSError, ValueError) as exc:
                record_event("chat.history_write_failed", exc)

        undo = None
        if self.undo_requested:
            undo = self.perform_undo(bound["session_id"], bound["user_message_id"], error)
            status = "undo"
        return TurnResult(
            status=status,
            session_id=bound["session_id"],
            user_message_id=bound["user_message_id"],
            turn_id=turn_id,
            reply=reply,
            content=content,
            error=error,
            error_code=error_code,
            exception=exception,
            undo=undo,
        )

    def end_turn(self, turn_id: int) -> bool:
        """只有匹配的活动 Turn 才能释放请求状态；缺失或过期 ID 一律拒绝。"""
        if turn_id is None:
            return False
        with self._lock:
            if self.active_turn_id != turn_id:
                return False
            self._ask_user_message_id = None
            self.active_turn = None
            self._cancel = None
            self._turn_settings = None
            if self._insertion is not None:
                self._insertion.settle()
                self._insertion = None
            return True

    def perform_undo(
        self,
        session_id: str | None = None,
        user_message_id: str | None = None,
        error: str | None = None,
    ) -> UndoOutcome:
        with self._lock:
            target_sid = self._undo_target_session_id or session_id or self.ask_in_flight
            target_mid = user_message_id or self._undo_target_message_id
            expected = self._undo_expected_message_id
        restored: str | None = None
        failed = False
        public_error = None
        if target_sid and target_mid:
            try:
                # 始终从磁盘加载目标会话：后台 Worker 的写入可能晚于切回时
                # 载入的内存对象，直接用当前对象会看不到刚追加的用户消息。
                target_session = self.sessions.load(target_sid)
                restored = self.runtime.undo(
                    target_session, message_id=target_mid, expected_latest=expected
                )
            except Exception as exc:
                failed = True
                record_event("undo.failed", exc)
                public_error = str(exc) if isinstance(exc, TurnUndoError) else None
                error = error or str(exc)
        with self._lock:
            queued_count = len(self._queue)
            self.pause_after_undo(restored is not None)
            self._undo_requested = False
            self._undo_target_session_id = None
            self._undo_target_message_id = None
        if error:
            record_event("chat.failed", error)
        return UndoOutcome(
            restored=restored,
            target_session_id=target_sid,
            failed=failed,
            error=error,
            queued_count=queued_count,
            paused=self.queue_paused_after_undo,
            public_error=public_error,
        )

    def undo_current(self, expected_message_id: str | None = None) -> str | None:
        return (
            self.runtime.undo(expected_latest=expected_message_id)
            if self.runtime.has_session
            else None
        )

    # ---------- 会话生命周期 ----------

    def browse(self, session_id: str) -> None:
        with self.scheduling.operation("switch"):
            if not self.session_exists(session_id):
                raise ConversationError(ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND)
            self.runtime.browse(session_id)

    def navigate(self, session_id: str | None) -> SwitchResult:
        with self.scheduling.operation("new" if session_id is None else "switch"):
            if session_id is not None and not self.session_exists(session_id):
                raise ConversationError(ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND)
            try:
                return self.switch(session_id)
            except (KeyError, OSError, ValueError) as exc:
                record_event("web.switch_failed", exc)
                raise ConversationError(
                    ErrorCode.SESSION_UNREADABLE, ErrorMessage.SESSION_COULD_NOT_BE_RESTORED
                ) from exc

    def switch(self, session_id: str | None) -> SwitchResult:
        stats: dict = {}
        if session_id is None:
            with self.runtime.service.work.write():
                stats = self.runtime.close(distill=False)
                self.runtime.start()
            return SwitchResult(None, None, stats)
        session = self.runtime.resume(session_id, close_current=True)
        return SwitchResult(session, f"{session.id} · {session.title()}", stats)

    def rename_current(self, title: str) -> None:
        self.runtime.rename(title)

    def rename_session(self, session_id: str, title: str) -> None:
        if session_id == self.current_id:
            self.runtime.rename(title)
        else:
            rename_session(self.sessions, self.sessions.load(session_id), title)

    def archive_guard(self, session_id: str) -> tuple[bool, str | None]:
        if self.scheduling.session_busy(session_id) or any(
            item.session_id == session_id for item in self._queue
        ):
            return False, "Session is generating or has queued tasks; try again later."
        if self._background_job and (job := self._background_job(session_id)):
            return (
                False,
                f"A background {job} task is running for this conversation. Try again when it finishes.",
            )
        return True, None

    def archive_session(self, session_id: str) -> None:
        self.set_archived(session_id, True)

    def set_archived(self, session_id: str, archived: bool) -> None:
        with self._lock, self.runtime.service.work.write():
            allowed, reason = self.archive_guard(session_id)
            if not allowed:
                raise SessionProtectedError(reason)
            self.sessions.set_archived(session_id, archived)
            if archived and self.current_id == session_id:
                # 会话记录已移走，关闭它会触发记忆提炼。
                self.runtime.start()
                self.scheduling.history_changed()

    def set_pinned(self, session_id: str, pinned: bool) -> str:
        with self._lock, self.runtime.service.work.write():
            return self.sessions.set_pinned(session_id, pinned)

    def delete_guard(self, session_id: str) -> tuple[bool, str | None]:
        if self.current_id == session_id:
            return False, "Archive the conversation before permanently deleting it."
        allowed, reason = self.archive_guard(session_id)
        if not allowed:
            return False, reason
        return self._source_guard(session_id)

    def _source_guard(self, session_id: str) -> tuple[bool, str | None]:
        try:
            reference = self.runtime.service.memory_referencing_session(session_id)
        except (OSError, ValueError) as exc:
            record_event("session.sources_unavailable", exc)
            return False, "Could not verify saved memory sources. The session was kept."
        if reference:
            return (
                False,
                f"Saved memory {reference} cites this session. Its original messages must be kept.",
            )
        return True, None

    def deletion_preview(
        self, session_id: str, *, archived: bool = False
    ) -> tuple[list[PendingItem], str]:
        with self.runtime.service.work.read():
            if not self.sessions.exists(session_id, archived=archived):
                raise KeyError(session_id)
            allowed, reason = self._source_guard(session_id)
            if not allowed:
                raise SessionProtectedError(reason)
            return self.runtime.service.queue.deletion_preview(session_id)

    def delete_session(
        self, session_id: str, pending_revision: str = "", *, confirmed: bool
    ) -> bool:
        with self.runtime.service.work.write():
            if not self.sessions.exists(session_id, archived=True):
                if self.sessions.exists(session_id):
                    raise ConversationError(
                        ErrorCode.ARCHIVE_REQUIRED,
                        ErrorMessage.ARCHIVE_THIS_CONVERSATION_BEFORE_PERMANENTLY_DELETING_IT,
                    )
                return False
            if not confirmed:
                raise ConversationError(
                    ErrorCode.CONFIRM_REQUIRED,
                    ErrorMessage.DELETING_A_SESSION_IS_PERMANENT_CONFIRM_THE_ACTION_FIRST,
                )
            allowed, reason = self.delete_guard(session_id)
            if not allowed:
                raise SessionProtectedError(reason)
            deleted = self.sessions.delete(
                session_id,
                archived=True,
                before_delete=lambda: self.runtime.service.queue.remove_for_session(
                    session_id, pending_revision
                ),
            )
            if deleted:
                self.clear_persisted_queue(session_id)
            return deleted

    def session_exists(self, session_id: str) -> bool:
        return self.sessions.exists(session_id)

    def reload_current_session(self, session_id: str) -> None:
        if self.current_id == session_id:
            self.runtime.session = self.sessions.load(session_id)

    def list_sessions(self, limit: int = 100) -> list[dict]:
        return self.sessions.list(limit, with_tokens=False)

    # ---------- 查询与压缩 ----------

    def status(self) -> dict:
        return self.runtime.status()

    def summary_text(self) -> str:
        return self.runtime.summary_text()

    def context_usage(self) -> int:
        return self.runtime.context_usage()

    def estimate_usage(self, session: Session) -> int:
        context, active_message_id = self._session_context(session.id)
        return self.runtime.estimate_usage(session, context, active_message_id=active_message_id)

    def estimate_saved_usage(self, session_id: str) -> int:
        context, active_message_id = self._session_context(session_id)
        return self.runtime.estimate_saved_usage(
            session_id, context, active_message_id=active_message_id
        )

    def _session_context(self, session_id: str | None) -> tuple[ContextManager, str | None]:
        """在当前回合结束前沿用该回合的预算和模型协议。"""
        with self._lock:
            if self._turn_settings and session_id and self.ask_in_flight == session_id:
                active_input = (
                    self._ask_user_message_id
                    if self._cancel and not self._cancel.is_set()
                    else None
                )
                return self._turn_settings.context, active_input
        return self.runtime.turn_settings().context, None

    def context_limits(self, session_id: str | None) -> ContextLimits:
        context, _ = self._session_context(session_id)
        return ContextLimits(
            context.config.context_window, context.config.compact_threshold, context.trigger_tokens
        )

    def force_compact(
        self, on_compaction: Callable[[CompactionPhase], None] | None = None
    ) -> list[str]:
        return self.runtime.force_compact(on_compaction=on_compaction)
