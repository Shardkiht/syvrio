"""管理单个对话的任务准入、排序和完成。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING, Any

from syvrio.backend.infra.base.errors import ErrorCode, ErrorMessage
from syvrio.backend.modules.memory import TurnUndoError
from syvrio.backend.modules.sessions import SESSION_ID_RE

from ...infra.observability.diagnostics import record_event
from ...infra.persistence.attachments import AttachmentBatch
from ...infra.persistence.errors import ConversationError
from .models import CommandResult, ExtraTurnInput, MessageEdit, TurnResult
from .protocols import CommandExecutor
from .turns import ConversationTurn, TurnEvents, TurnRegistry

WAIT_TIMEOUT_SECONDS = 30.0
SHUTDOWN_TIMEOUT_SECONDS = 15.0

if TYPE_CHECKING:
    from .conversation import ConversationUseCases


class ConversationScheduler:
    wait_timeout: float = WAIT_TIMEOUT_SECONDS
    shutdown_timeout: float = SHUTDOWN_TIMEOUT_SECONDS

    def __init__(
        self,
        conversation: ConversationUseCases,
        lock: threading.RLock,
        registry: TurnRegistry | None = None,
        settings_lock: threading.RLock | None = None,
        *,
        wait_timeout: float | None = None,
        shutdown_timeout: float | None = None,
    ) -> None:
        self.wait_timeout = float(type(self).wait_timeout if wait_timeout is None else wait_timeout)
        self.shutdown_timeout = float(
            type(self).shutdown_timeout if shutdown_timeout is None else shutdown_timeout
        )
        self.conversation = conversation
        self._lock = lock
        self.registry = registry if registry is not None else TurnRegistry()
        self.settings_lock = settings_lock if settings_lock is not None else threading.RLock()
        self.command_lock = threading.Lock()
        self.on_idle: Callable[[], None] | None = None
        self._editing = False
        self._operation: str | None = None
        self._promoting_turns: set[int] = set()
        self._closed = False
        self._shutdown_remaining: list[tuple[str, str]] = []
        self._revision = 0

    def _notify_idle(self) -> None:
        if self.on_idle and not self._closed:
            self.on_idle()

    @property
    def busy(self) -> bool:
        return bool(
            self.conversation.active_turn
            or self.conversation.has_queued
            or self._editing
            or self._operation
        )

    def session_busy(self, session_id: str) -> bool:
        # 后台任务查询时已持有 Vault 锁。此处再获取准入锁，
        # 会与启动回合或归档时的加锁顺序相反。
        return self.conversation.ask_in_flight == session_id or (
            self.conversation.current_id == session_id and self.busy
        )

    def activity(self) -> tuple[bool, int | None]:
        with self._lock:
            return self.busy, self.conversation.active_turn_id

    def history_changed(self) -> None:
        with self._lock:
            self._revision += 1

    def check_session(self, session_id: str | None, *, exact: bool = False) -> None:
        with self._lock:
            if (exact or session_id is not None) and session_id != self.conversation.current_id:
                raise ConversationError(
                    ErrorCode.SESSION_MISMATCH,
                    ErrorMessage.A_DIFFERENT_SESSION_IS_SELECTED_REFRESH_FIRST,
                )

    def _require_open(self) -> None:
        if self._editing:
            raise ConversationError(ErrorCode.BUSY, ErrorMessage.A_MESSAGE_EDIT_IS_IN_PROGRESS)
        if self._closed:
            raise ConversationError(
                ErrorCode.SHUTTING_DOWN, ErrorMessage.THE_SERVICE_IS_SHUTTING_DOWN
            )

    def _require_not_mutating_navigation(self) -> None:
        if self._operation in {"switch", "new", "undo"}:
            raise ConversationError(
                ErrorCode.BUSY,
                ErrorMessage.ANOTHER_OPERATION_IS_STILL_RUNNING_WAIT_FOR_IT_TO_FINISH,
            )

    def _require_blank_session_idle(self, session_id: str | None) -> None:
        if session_id is None and (self._operation or self.conversation.active_turn):
            raise ConversationError(
                ErrorCode.BUSY,
                ErrorMessage.ANOTHER_OPERATION_IS_STILL_RUNNING_WAIT_FOR_IT_TO_FINISH,
            )

    @contextmanager
    def operation(self, name: str, *, require_idle: bool = True) -> Iterator[None]:
        with self._lock:
            self._require_open()
        if not self.command_lock.acquire(blocking=False):
            raise ConversationError(
                ErrorCode.BUSY,
                ErrorMessage.ANOTHER_OPERATION_IS_STILL_RUNNING_WAIT_FOR_IT_TO_FINISH,
            )
        entered = False
        try:
            with self._lock:
                self._require_open()
                if require_idle and self.conversation.active_turn:
                    raise ConversationError(
                        ErrorCode.BUSY, ErrorMessage.A_REPLY_IS_BEING_GENERATED_STOP_IT_OR_WAIT
                    )
                if require_idle and self.conversation.has_queued:
                    raise ConversationError(
                        ErrorCode.BUSY, ErrorMessage.THIS_SESSION_STILL_HAS_QUEUED_MESSAGES
                    )
                if require_idle:
                    self._operation = name
                    entered = True
            try:
                yield
            finally:
                if entered:
                    with self._lock:
                        self._operation = None
        finally:
            self.command_lock.release()
            if entered:
                with self._lock:
                    self._start_next()

    def execute_command(
        self,
        commands: CommandExecutor,
        line: str,
        session_id: str | None,
        confirmed: bool,
        expected_message_id: str | None = None,
    ) -> CommandResult:
        result = self._execute_command(commands, line, session_id, confirmed, expected_message_id)
        if result.refresh_history:
            self.history_changed()
        return result

    def _execute_command(
        self,
        commands: CommandExecutor,
        line: str,
        session_id: str | None,
        confirmed: bool,
        expected_message_id: str | None,
    ) -> CommandResult:
        name, argument = commands.parse(line)
        if expected_message_id is not None and (name != "undo" or not session_id):
            raise ConversationError(
                ErrorCode.INVALID_REQUEST, ErrorMessage.A_MESSAGE_TARGET_REQUIRES_UNDO_AND_A_SESSION
            )
        target = (
            {"expected_message_id": expected_message_id} if expected_message_id is not None else {}
        )
        if not commands.is_mutating(name, argument):
            with self._lock:
                self.check_session(session_id)
                busy = self.conversation.ask_active
            return commands.execute(line, busy=busy, confirmed=confirmed)
        turn_setting = commands.changes_turn_settings(name, argument)
        occupied_operation = False
        with self._lock:
            self._require_open()
            self.check_session(session_id)
            if name == "new" and self.conversation.has_queued:
                raise ConversationError(
                    ErrorCode.BUSY, ErrorMessage.THIS_SESSION_STILL_HAS_QUEUED_MESSAGES
                )
            active = self.conversation.active_turn
            if name == "undo" and active is not None:
                if active.undo_claimed:
                    return CommandResult("busy", "undo", "undo", "Undo already in progress.")
                result = commands.execute(line, busy=True, confirmed=confirmed, **target)
                active.undo_claimed = bool((result.data or {}).get("undo_pending"))
            else:
                if not self.command_lock.acquire(blocking=False):
                    raise ConversationError(
                        ErrorCode.BUSY,
                        ErrorMessage.ANOTHER_COMMAND_IS_STILL_RUNNING_WAIT_FOR_IT_TO_FINISH,
                    )
                if not turn_setting:
                    self._operation = name or "command"
                    occupied_operation = True
        if name == "undo" and active is not None:
            if not active.undo_claimed:
                return result
            active.finished.wait()
            outcome = active.undone
            restored = outcome.restored if outcome else None
            if outcome is None or outcome.failed:
                message = (
                    outcome.public_error if outcome else None
                ) or "Unable to undo the last turn."
                return CommandResult(
                    "error",
                    "undo",
                    "undo",
                    message,
                    {"restored": None},
                    session_id=outcome.target_session_id if outcome else None,
                )
            return CommandResult(
                "ok",
                "undo",
                "undo",
                "Last turn undone." if restored is not None else "Nothing to undo.",
                {"restored": restored},
                session_id=outcome.target_session_id,
                refresh_sessions=restored is not None,
                refresh_history=restored is not None,
            )
        try:
            with self.settings_lock if turn_setting else nullcontext():
                return commands.execute(
                    line, busy=active is not None, confirmed=confirmed, **target
                )
        finally:
            if occupied_operation:
                with self._lock:
                    self._operation = None
            self.command_lock.release()
            if occupied_operation and name != "undo":
                with self._lock:
                    self._start_next()

    @staticmethod
    def _chat_text(message: str, *, has_attachments: bool = False) -> str:
        text = message.strip()
        if not text and not has_attachments:
            raise ConversationError(ErrorCode.EMPTY_MESSAGE, ErrorMessage.MESSAGE_CANNOT_BE_EMPTY)
        if text.startswith("/"):
            raise ConversationError(
                ErrorCode.COMMAND_REQUIRED,
                ErrorMessage.SUBMIT_SLASH_COMMANDS_THROUGH_THE_COMMAND_INTERFACE,
            )
        return text

    def submit(
        self,
        message: str,
        session_id: str | None,
        attachments: AttachmentBatch | None = None,
        *,
        submission_id: str | None = None,
    ) -> ConversationTurn:
        text = self._chat_text(message, has_attachments=bool(attachments and attachments.files))
        with self._lock:
            self._require_open()
            self._require_not_mutating_navigation()
            if session_id is not None:
                if not SESSION_ID_RE.fullmatch(session_id):
                    raise ConversationError(
                        ErrorCode.INVALID_SESSION_ID, ErrorMessage.INVALID_SESSION_ID
                    )
                if not self.conversation.session_exists(session_id):
                    raise ConversationError(
                        ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND
                    )
            self.check_session(session_id, exact=True)
            self._require_blank_session_idle(session_id)
            if session_id is None:
                session_id = self.conversation.runtime.ensure_session().id
            turn = ConversationTurn(session_id, text, attachments, submission_id=submission_id)
            if (
                self.conversation.active_turn
                or self._operation
                or (self.conversation.has_queued and not self.conversation.queue_paused_after_undo)
            ):
                self.conversation.enqueue_turn(turn)
            else:
                self._launch(turn)
                self.conversation.resume_after_undo()
            self.registry.remember(turn)
            return turn

    def submit_once(
        self,
        submission_id: str,
        message: str,
        session_id: str | None,
        attachments: AttachmentBatch | None = None,
    ) -> dict:
        return self.registry.submit_once(
            self.conversation.sessions.receipts,
            submission_id,
            message,
            session_id,
            attachments,
            lambda: self.submit(message, session_id, attachments, submission_id=submission_id),
        )

    def submit_batch(
        self,
        entries: list[tuple[str, str, AttachmentBatch | None]],
        session_id: str | None,
    ) -> tuple[str, ConversationTurn | None, list[ConversationTurn]]:
        validated: list[tuple[str, str, AttachmentBatch | None]] = [
            (
                submission_id,
                self._chat_text(message, has_attachments=bool(attachments and attachments.files)),
                attachments,
            )
            for submission_id, message, attachments in entries
        ]
        with self._lock:
            self._require_open()
            self._require_not_mutating_navigation()
            if session_id is not None:
                if not SESSION_ID_RE.fullmatch(session_id):
                    raise ConversationError(
                        ErrorCode.INVALID_SESSION_ID, ErrorMessage.INVALID_SESSION_ID
                    )
                if not self.conversation.session_exists(session_id):
                    raise ConversationError(
                        ErrorCode.SESSION_NOT_FOUND, ErrorMessage.SESSION_NOT_FOUND
                    )
            self.check_session(session_id, exact=True)
            self._require_blank_session_idle(session_id)
            if session_id is None:
                session_id = self.conversation.runtime.ensure_session().id
            turns = [
                ConversationTurn(session_id, text, attachments, submission_id=submission_id)
                for submission_id, text, attachments in validated
            ]
            if (
                self.conversation.active_turn
                or self._operation
                or (self.conversation.has_queued and not self.conversation.queue_paused_after_undo)
            ):
                self.conversation.enqueue_turns(turns)
                for turn in turns:
                    self.registry.remember(turn)
                return "queued", None, turns
            # 空闲时整批合入同一回合直接发送给模型，各自保留独立用户消息气泡，不拆入队列。
            primary = self._merge_queued_batch(turns)
            for turn in turns:
                self.registry.remember(turn)
            self._launch(primary)
            self.conversation.resume_after_undo()
            return "started", primary, turns

    def _resolve_existing_batch(
        self, existing_turns: list[ConversationTurn]
    ) -> tuple[str, ConversationTurn | None]:
        with self._lock:
            active = self.conversation.active_turn
            existing_ids = {turn.turn_id for turn in existing_turns}
            if active is not None:
                active_ids = {active.turn_id, *(extra.turn_id for extra in active.merged_turns)}
                if existing_ids & active_ids:
                    return "started", active
            queued_ids = {item["turn_id"] for item in self.conversation.queued_receipts()}
            if existing_ids & queued_ids:
                return "queued", None
            return "history_only", None

    def submit_batch_once(
        self,
        items: list[tuple[str, str, AttachmentBatch | None]],
        session_id: str | None,
    ) -> dict[str, Any]:
        return self.registry.submit_batch_once(
            self.conversation.sessions.receipts,
            items,
            session_id,
            lambda fresh: self.submit_batch(fresh, session_id),
            resolve_existing=self._resolve_existing_batch,
        )

    def replace(
        self,
        receipt_owner: str,
        message_id: str,
        message: str,
        session_id: str | None,
        attachments: AttachmentBatch | None,
        *,
        timeout: float | None = None,
    ) -> ConversationTurn:
        text = self._chat_text(message, has_attachments=bool(attachments and attachments.files))
        if not session_id:
            raise ConversationError(
                ErrorCode.INVALID_REQUEST, ErrorMessage.EDITING_A_MESSAGE_REQUIRES_ITS_SESSION
            )
        files = tuple((item.name, item.sha256) for item in attachments.files) if attachments else ()
        edit = MessageEdit(receipt_owner, message_id, text, files)
        with self._lock:
            self._require_open()
            self.check_session(session_id, exact=True)
            prior = self.registry.replacement(session_id, edit)
            if prior is not None:
                if prior.edit != edit:
                    raise ConversationError(
                        ErrorCode.EDIT_CONFLICT,
                        ErrorMessage.THIS_MESSAGE_ALREADY_HAS_A_DIFFERENT_REPLACEMENT,
                    )
                if attachments:
                    attachments.discard()
                return prior
            if self._operation:
                raise ConversationError(
                    ErrorCode.BUSY,
                    ErrorMessage.ANOTHER_OPERATION_IS_STILL_RUNNING_WAIT_FOR_IT_TO_FINISH,
                )
            active = self.conversation.active_turn
            if active and active.undo_claimed:
                raise ConversationError(ErrorCode.BUSY, ErrorMessage.UNDO_ALREADY_IN_PROGRESS)
            latest = (
                self.conversation.ask_user_message_id
                if active
                else self.conversation.current.last_user_message_id()
            )
            if latest != message_id:
                raise ConversationError(
                    ErrorCode.EDIT_CONFLICT,
                    ErrorMessage.THIS_MESSAGE_IS_NO_LONGER_THE_LATEST_REFRESH_THE_CONVERSATION,
                )
            self._editing = True
            self.conversation.pause_after_undo(True)
            if active:
                self.conversation.request_cancel()
        wait_limit = self.wait_timeout if timeout is None else float(timeout)
        try:
            if active and not active.finished.wait(wait_limit):
                error = TimeoutError(
                    f"Timed out after {wait_limit:.2f}s waiting for the active turn to stop before edit."
                )
                record_event("web.edit_admission_failed", error)
                self.conversation.resume_after_undo()
                raise ConversationError(
                    ErrorCode.EDIT_NOT_SENT,
                    ErrorMessage.EDIT_TIMED_OUT_WAITING_FOR_THE_CURRENT_REPLY_TO_STOP,
                )
            turn = ConversationTurn(session_id, text, attachments, edit=edit)
            try:
                with self._lock:
                    if self._closed:
                        raise ConversationError(
                            ErrorCode.SHUTTING_DOWN, ErrorMessage.THE_SERVICE_IS_SHUTTING_DOWN
                        )
                    self._launch(turn)
                    self.registry.remember(turn)
                    self.conversation.resume_after_undo()
            except Exception as exc:
                record_event("web.edit_admission_failed", exc)
                raise ConversationError(
                    ErrorCode.EDIT_NOT_SENT, ErrorMessage.THE_ORIGINAL_TURN_WAS_KEPT_RETRY_THIS_EDIT
                ) from exc
            turn.saved_or_closed.wait()
            if turn.message_id is None:
                if turn.edit_conflict:
                    raise ConversationError(ErrorCode.EDIT_CONFLICT, turn.edit_conflict)
                raise ConversationError(
                    ErrorCode.EDIT_NOT_SENT, ErrorMessage.THE_ORIGINAL_TURN_WAS_KEPT_RETRY_THIS_EDIT
                )
            return turn
        finally:
            with self._lock:
                self._editing = False
                self._start_next()
            self._notify_idle()

    def retry(self, session_id: str, message_id: str) -> ConversationTurn:
        """在不新增用户消息的前提下重生成会话最后一轮的新版本。"""
        if not session_id or not SESSION_ID_RE.fullmatch(session_id):
            raise ConversationError(ErrorCode.INVALID_SESSION_ID, ErrorMessage.INVALID_SESSION_ID)
        with self._lock:
            self._require_open()
            self.check_session(session_id, exact=True)
            if self._operation:
                raise ConversationError(
                    ErrorCode.BUSY,
                    ErrorMessage.ANOTHER_OPERATION_IS_STILL_RUNNING_WAIT_FOR_IT_TO_FINISH,
                )
            if self.conversation.active_turn:
                raise ConversationError(
                    ErrorCode.BUSY,
                    ErrorMessage.A_REPLY_IS_BEING_GENERATED_STOP_IT_OR_WAIT,
                )
            inputs = self.conversation.current.latest_turn_inputs()
            if not inputs or not any(item.get("id") == message_id for item in inputs):
                raise ConversationError(
                    ErrorCode.EDIT_CONFLICT,
                    ErrorMessage.THIS_MESSAGE_IS_NO_LONGER_THE_LATEST_REFRESH_THE_CONVERSATION,
                )
            root_id = str(inputs[0]["id"])
            root_text = str(inputs[0].get("content") or "")
            turn = ConversationTurn(
                session_id,
                root_text,
                retry_turn_root=root_id,
                message_id=root_id,
            )
            self._launch(turn)
            self.registry.remember(turn)
            return turn

    def _launch(self, turn: ConversationTurn) -> None:
        self.registry.remember(turn)
        for extra in turn.merged_turns:
            self.registry.remember(extra)
        events = TurnEvents(turn)
        try:
            with self.settings_lock:
                runtime = self.conversation.runtime
                if runtime.model_config is not runtime.service.config.llm:
                    runtime.reload_llm(runtime.service.config)
                token = self.conversation.begin_turn(turn.session_id, turn=turn)
            events.start()
            worker = threading.Thread(
                target=self._worker,
                args=(turn, token, events),
                daemon=True,
                name=f"syvrio-turn-{turn.turn_id}",
            )
            worker.start()
        except Exception as exc:
            self.conversation.end_turn(turn.turn_id)
            events.finish("failed", message="Could not start a request.", code="request_failed")
            self._close_turn(turn, events)
            for extra in turn.merged_turns:
                extra_events = TurnEvents(extra)
                extra_events.finish(
                    "failed", message="Could not start a request.", code="request_failed"
                )
                self._close_turn(extra, extra_events)
            turn.merged_turns.clear()
            record_event("web.worker_failed", exc)
            raise ConversationError(
                ErrorCode.TURN_UNAVAILABLE, ErrorMessage.COULD_NOT_START_A_REQUEST
            ) from exc

    @staticmethod
    def _close_turn(turn: ConversationTurn, events: TurnEvents) -> None:
        try:
            if turn.message_id is None and turn.attachments and turn.attachments.folder.is_dir():
                turn.attachments.discard()
        except OSError as exc:
            record_event("web.turn_failed", exc)
        finally:
            events.close()
            turn.finished.set()

    def _worker(self, turn: ConversationTurn, token: threading.Event, events: TurnEvents) -> None:
        extra_inputs = [
            ExtraTurnInput(
                text=extra.line,
                attachments=extra.attachments,
                delivery=(extra.submission_id, extra.turn_id)
                if extra.submission_id is not None
                else None,
                on_saved=lambda mid, target=extra: setattr(target, "message_id", mid),
            )
            for extra in turn.merged_turns
        ]
        try:
            result = self.conversation.run_turn(
                turn.line,
                events.callbacks(),
                token,
                turn.session_id,
                **({"attachments": turn.attachments} if turn.attachments else {}),
                **({"replace_message_id": turn.edit.message_id} if turn.edit else {}),
                **(
                    {"retry_turn_root": turn.retry_turn_root}
                    if turn.retry_turn_root is not None
                    else {}
                ),
                **({"submission_id": turn.submission_id} if turn.submission_id is not None else {}),
                **({"extra_inputs": extra_inputs} if extra_inputs else {}),
            )
        except Exception as exc:
            record_event("web.turn_failed", exc)
            result = TurnResult(
                status="failed",
                error="Request failed unexpectedly.",
                error_code="request_failed",
            )

        with self._lock:
            try:
                self._finish_result(turn, result, events)
            except Exception as exc:
                record_event("web.turn_failed", exc)
                events.finish(
                    "failed", message="Request failed unexpectedly.", code="request_failed"
                )
                self._finish_merged_turns(
                    turn,
                    TurnResult(
                        status="failed",
                        error="Request failed unexpectedly.",
                        error_code="request_failed",
                    ),
                )
            finally:
                self.conversation.end_turn(turn.turn_id)
                self._revision += 1
                if turn.edit and turn.message_id is None:
                    self.conversation.pause_after_undo(True)
                self._close_turn(turn, events)
                self._start_next()
        self._notify_idle()

    def _finish_result(
        self, turn: ConversationTurn, result: TurnResult, events: TurnEvents
    ) -> None:
        if turn.edit and isinstance(result.exception, TurnUndoError):
            turn.edit_conflict = str(result.exception)
        turn.undone = result.undo
        if turn.undone is None and self.conversation.undo_requested:
            turn.undone = self.conversation.perform_undo(
                result.session_id, result.user_message_id, result.error
            )
        if turn.undone and turn.undone.restored is not None and turn.undone.target_session_id:
            try:
                self.conversation.reload_current_session(turn.undone.target_session_id)
            except (KeyError, OSError, ValueError) as exc:
                record_event("web.history_unreadable", exc)
        events.finish_result(result)
        self._finish_merged_turns(turn, result)

    def _finish_merged_turns(self, turn: ConversationTurn, result: TurnResult) -> None:
        for extra in turn.merged_turns:
            if extra.message_id is None and result.status == "ok":
                extra.message_id = turn.message_id
            if (
                extra.submission_id is not None
                and result.session_id
                and extra.message_id is not None
            ):
                try:
                    self.conversation.sessions.receipts.complete(
                        extra.submission_id, result.session_id, extra.turn_id
                    )
                except ValueError:
                    pass
            extra_events = TurnEvents(extra)
            extra_events.start()
            extra_events.finish_result(result)
            self._close_turn(extra, extra_events)
        turn.merged_turns.clear()

    @staticmethod
    def _merge_queued_batch(batch: list[ConversationTurn]) -> ConversationTurn:
        primary = batch[0]
        if len(batch) == 1:
            return primary
        # 多条排队消息在同一回合内一起送给模型，但各自保留独立的用户消息正文与附件，不拼成一条气泡。
        for extra in batch[1:]:
            primary.merged_turns.append(extra)
        return primary

    def _start_next(self) -> None:
        if (
            self._closed
            or self._editing
            or self._operation
            or self.conversation.active_turn
            or self.conversation.queue_paused_after_undo
        ):
            return
        while True:
            next_sid = self.conversation.next_queued_session_id()
            if next_sid is None or next_sid != self.conversation.current_id:
                return
            batch = self.conversation.take_next_batch()
            if not batch:
                return
            pending = self._merge_queued_batch(batch)
            if pending.session_id != self.conversation.current_id:
                pending.merged_turns.clear()
                self.conversation.requeue_front(batch)
                return
            try:
                self._launch(pending)
            except ConversationError:
                continue
            break

    def queue_state(self) -> dict:
        with self._lock:
            active = self.conversation.active_turn
            return {
                "session_id": self.conversation.current_id,
                "active": active.receipt() if active else None,
                "waiting": self.conversation.queued_receipts(),
                "paused": self.conversation.queue_paused_after_undo,
                "revision": self._revision,
            }

    def update_queued(self, turn_id: int, message: str) -> dict:
        with self._lock:
            self._require_open()
            return self.conversation.update_queued(turn_id, message)

    def resume_queued(self) -> dict:
        with self._lock:
            self._require_open()
            self.conversation.resume_after_undo()
            self._start_next()
            return self.queue_state()

    def _wait_for_insertion(self, request, timeout: float | None) -> None:
        wait_limit = self.wait_timeout if timeout is None else float(timeout)
        if request.finished.wait(wait_limit):
            return
        if self.conversation.withdraw_insertion(request):
            error = TimeoutError(
                f"Timed out after {wait_limit:.2f}s waiting for the reply to accept an inserted message."
            )
            record_event("web.turn_failed", error)
            raise ConversationError(
                ErrorCode.INSERTION_UNAVAILABLE,
                ErrorMessage.TIMED_OUT_WAITING_FOR_THE_REPLY_TO_ACCEPT_THE_MESSAGE,
            )
        if request.finished.is_set():
            return
        error = TimeoutError(
            f"Timed out after {wait_limit:.2f}s waiting for the reply to accept an inserted message."
        )
        record_event("web.turn_failed", error)
        raise ConversationError(
            ErrorCode.INSERTION_UNAVAILABLE,
            ErrorMessage.TIMED_OUT_WAITING_FOR_THE_REPLY_TO_ACCEPT_THE_MESSAGE,
        )

    def promote_queued(self, turn_id: int, *, timeout: float | None = None) -> str:
        """运行中将排队消息安全边界插队；空闲/暂停时直接手动发送该条排队消息。"""
        with self._lock:
            self._require_open()
            if turn_id in self._promoting_turns:
                raise ConversationError(
                    ErrorCode.INSERTION_UNAVAILABLE,
                    ErrorMessage.CANNOT_INSERT_NOW_ENTER_QUEUES_THE_MESSAGE,
                )
            turn = self.conversation.find_queued(turn_id)
            active_turn_id = self.conversation.active_turn_id
            if active_turn_id is None:
                if self._editing or self._operation:
                    raise ConversationError(
                        ErrorCode.BUSY,
                        ErrorMessage.ANOTHER_OPERATION_IS_STILL_RUNNING_WAIT_FOR_IT_TO_FINISH,
                    )
                self.check_session(turn.session_id, exact=True)
                removed = self.conversation.remove_queued(turn_id)
                self._launch(removed)
                return "started"
            if turn.attachments:
                raise ConversationError(
                    ErrorCode.INSERTION_UNAVAILABLE,
                    ErrorMessage.QUEUED_MESSAGES_WITH_ATTACHMENTS_CANNOT_BE_INSERTED_MID_TURN,
                )
            request = self.conversation.insert_message(active_turn_id, turn.line)
            if request is not None:
                request.queued_turn_id = turn_id
                self._promoting_turns.add(turn_id)
        if request is None:
            raise ConversationError(
                ErrorCode.INSERTION_UNAVAILABLE,
                ErrorMessage.CANNOT_INSERT_NOW_ENTER_QUEUES_THE_MESSAGE,
            )
        try:
            self._wait_for_insertion(request, timeout)
            if request.requeued:
                return "queued"
            if not request.applied:
                raise ConversationError(
                    ErrorCode.INSERTION_UNAVAILABLE, ErrorMessage.THE_MESSAGE_WAS_NOT_INSERTED
                )
            with self._lock:
                try:
                    removed = self.conversation.remove_queued(turn_id)
                except ConversationError:
                    return "inserted"
                self._cancel_queued(removed)
            return "inserted"
        finally:
            with self._lock:
                self._promoting_turns.discard(turn_id)

    def remove_queued(self, turn_id: int) -> None:
        with self._lock:
            self._cancel_queued(self.conversation.remove_queued(turn_id))

    def _cancel_queued(self, turn: ConversationTurn) -> None:
        events = TurnEvents(turn)
        events.finish("cancelled")
        self._close_turn(turn, events)

    def insert(
        self, turn_id: int, session_id: str | None, message: str, *, timeout: float | None = None
    ) -> str:
        with self._lock:
            self._require_open()
            if self.conversation.active_turn_id != turn_id:
                raise ConversationError(
                    ErrorCode.INACTIVE_TURN, ErrorMessage.THIS_REPLY_HAS_ALREADY_FINISHED
                )
            self.check_session(session_id, exact=True)
            request = self.conversation.insert_message(turn_id, message)
        if request is None:
            raise ConversationError(
                ErrorCode.INSERTION_UNAVAILABLE,
                ErrorMessage.CANNOT_INSERT_NOW_ENTER_QUEUES_THE_MESSAGE,
            )
        self._wait_for_insertion(request, timeout)
        if request.requeued:
            return "queued"
        if not request.applied:
            raise ConversationError(
                ErrorCode.INSERTION_UNAVAILABLE, ErrorMessage.THE_MESSAGE_WAS_NOT_INSERTED
            )
        return "inserted"

    def cancel(self, turn_id: int) -> bool:
        with self._lock:
            return (
                self.conversation.active_turn_id == turn_id and self.conversation.request_cancel()
            )

    def cancel_active(self) -> None:
        with self._lock:
            if self.conversation.active_turn is not None:
                self.conversation.request_cancel()

    def shutdown_remaining(self) -> list[tuple[str, str]]:
        with self._lock:
            return list(self._shutdown_remaining)

    def shutdown(self, *, timeout: float | None = None, persist: bool = True) -> bool:
        with self._lock:
            if self._closed:
                return False
            self._closed = True
            drained = self.conversation.drain_queue()
            for turn in drained:
                self._cancel_queued(turn)
            active = self.conversation.active_turn
            if active:
                self.conversation.request_cancel()
        if active:
            wait_limit = self.shutdown_timeout if timeout is None else float(timeout)
            if not active.finished.wait(wait_limit):
                logging.getLogger(__name__).warning(
                    "Timed out after %.1fs waiting for active turn %s to stop during shutdown",
                    wait_limit,
                    active.turn_id,
                )
        with self._lock:
            requeued = self.conversation.drain_queue()
            for turn in requeued:
                self._cancel_queued(turn)
            combined = [
                (turn.session_id, turn.line)
                for turn in (*requeued, *drained)
                if isinstance(turn.session_id, str) and turn.session_id and turn.line.strip()
            ]
            self._shutdown_remaining = combined
        if persist:
            self.conversation.persist_shutdown_queue(combined)
        return True
