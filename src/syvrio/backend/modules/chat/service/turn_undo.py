"""最新回合的原子撤销与编辑替换事务。"""

from __future__ import annotations

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.persistence import new_message_id
from syvrio.backend.modules.memory import MemoryService, TurnJournal, TurnUndoError
from syvrio.backend.modules.sessions import Session, SessionGateway


def undo_turn(
    service: MemoryService,
    sessions: SessionGateway,
    target_session: Session,
    message_id: str | None = None,
    *,
    expected_latest: str | None = None,
    replacement: dict | None = None,
) -> str | None:
    """在写锁内撤销最新回合（含工具写入恢复），可选在同一事务中写入替代消息。"""
    with service.work.write():
        # 在追加和回滚使用的同一把锁内重新核对已保存的末尾记录。
        live = sessions.load(target_session.id)
        if expected_latest is not None and live.last_user_message_id() != expected_latest:
            raise TurnUndoError(
                ErrorMessage.THIS_MESSAGE_IS_NO_LONGER_THE_LATEST_REFRESH_THE_CONVERSATION
            )
        result = _undo_locked(service, sessions, live, message_id, replacement)
        sessions.publish_records(target_session, live)
        return result


def _undo_locked(
    service: MemoryService,
    sessions: SessionGateway,
    target_session: Session,
    message_id: str | None,
    replacement: dict | None,
) -> str | None:
    records = target_session.active_records()
    if message_id:
        target = next(
            (
                record
                for record in records
                if record.get("id") == message_id
                and record.get("type") == "message"
                and record.get("role") == "user"
            ),
            None,
        )
    else:
        target = next(
            (
                record
                for record in reversed(records)
                if record.get("type") == "message" and record.get("role") == "user"
            ),
            None,
        )
    if target is None:
        return None
    inputs = target_session.latest_turn_inputs()
    if not any(record.get("id") == target["id"] for record in inputs):
        raise TurnUndoError(ErrorMessage.ONLY_THE_LATEST_TURN_CAN_BE_UNDONE)
    root_id = inputs[0]["id"]
    events = [{"type": "undo", "id": new_message_id(), "message_id": root_id}]
    if replacement is not None:
        events.append(replacement)
    journal = TurnJournal(service.paths, target_session.id, root_id)
    with service.work.write():
        first = records.index(inputs[0])
        if not journal.has_effects() and any(
            record.get("turn_undo_recorded") is True for record in records[first:]
        ):
            raise TurnUndoError(
                ErrorMessage.THIS_TURN_S_UNDO_RECORDS_ARE_MISSING_RESTORE_A_COMPLETE
            )
        live = sessions.load(target_session.id)
        if live.latest_turn_inputs() != inputs:
            raise TurnUndoError(ErrorMessage.THE_LATEST_TURN_CHANGED_REFRESH_BEFORE_UNDOING)
        restored = journal.restore()
        if restored:
            service.audit.write(
                "undo_tool_writes",
                session=target_session.id,
                message=root_id,
                entities=restored,
            )
        sessions.append_event_transactionally(target_session, *events)
        live = sessions.load(target_session.id)
        target_session.records = live.records
    return "\n\n".join(str(record.get("content") or "") for record in inputs)


def _retry_input_signature(inputs: list[dict]) -> list[tuple]:
    return [
        (
            str(item.get("id")),
            str(item.get("content") or ""),
            tuple(
                (
                    str(part.get("id")),
                    str(part.get("name")),
                    str(part.get("media_type")),
                    str(part.get("sha256")),
                    int(part.get("size")),
                )
                for part in item.get("attachments") or ()
            ),
        )
        for item in inputs
    ]


def previous_retry_attempt(sessions: SessionGateway, session_id: str, turn_root: str) -> str | None:
    """只读读取重试前该回合处于激活状态的有效版本。"""
    try:
        live = sessions.load(session_id)
    except (KeyError, OSError, ValueError):
        return None
    inputs = live.latest_turn_inputs()
    resolved_root = (
        str(inputs[0]["id"])
        if inputs and any(record.get("id") == turn_root for record in inputs)
        else turn_root
    )
    for record in reversed(live.active_records(include_failures=True)):
        if record.get("turn_root") == resolved_root and record.get("attempt_id"):
            return str(record["attempt_id"])
    return None


def restore_retry_attempt(
    service: MemoryService,
    sessions: SessionGateway,
    target_session: Session | None,
    session_id: str,
    turn_root: str,
    attempt_id: str,
    previous_attempt_id: str,
) -> bool:
    """空重试未写出任何输出时切回重试前的有效版本，避免历史全部处于 inactive。"""
    with service.work.write():
        live = sessions.load(session_id)
        selected = False
        has_output = False
        for record in live.records:
            if record.get("turn_root") != turn_root:
                continue
            if record.get("type") == "select_attempt" and record.get("attempt_id") == attempt_id:
                selected = True
            elif (
                record.get("type") in ("assistant", "tool", "turn_failed")
                and record.get("attempt_id") == attempt_id
            ):
                has_output = True
        if not selected or has_output:
            return False
        sessions.append_event_transactionally(
            target_session or live,
            {
                "type": "select_attempt",
                "turn_root": turn_root,
                "attempt_id": previous_attempt_id,
            },
        )
        refreshed = sessions.load(session_id)
        sessions.publish_records(target_session or live, refreshed)
        return True


def prepare_retry_turn(
    service: MemoryService,
    sessions: SessionGateway,
    target_session: Session,
    expected_message_id: str,
    new_attempt_id: str,
    *,
    validated_inputs: list[dict] | None = None,
) -> list[dict]:
    """在写锁内准备纯重试：撤回上一版工具记忆副作用并切换至新版本，保留原用户消息与附件。"""
    with service.work.write():
        live = sessions.load(target_session.id)
        inputs = live.latest_turn_inputs()
        if not inputs or not any(record.get("id") == expected_message_id for record in inputs):
            raise TurnUndoError(ErrorMessage.ONLY_THE_LATEST_TURN_CAN_BE_UNDONE)
        if validated_inputs is not None and _retry_input_signature(
            inputs
        ) != _retry_input_signature(validated_inputs):
            raise TurnUndoError(ErrorMessage.THE_LATEST_TURN_CHANGED_REFRESH_BEFORE_UNDOING)
        root_id = inputs[0]["id"]
        records = live.active_records()
        first = records.index(inputs[0])
        journal = TurnJournal(service.paths, target_session.id, root_id)
        if not journal.has_effects() and any(
            record.get("turn_undo_recorded") is True for record in records[first:]
        ):
            raise TurnUndoError(
                ErrorMessage.THIS_TURN_S_UNDO_RECORDS_ARE_MISSING_RESTORE_A_COMPLETE
            )
        restored = journal.restore()
        if restored:
            service.audit.write(
                "undo_tool_writes",
                session=target_session.id,
                message=root_id,
                entities=restored,
            )
        sessions.append_event_transactionally(
            target_session,
            {
                "type": "select_attempt",
                "turn_root": root_id,
                "attempt_id": new_attempt_id,
                "undo_cleared": True,
            },
        )
        refreshed = sessions.load(target_session.id)
        target_session.records = refreshed.records
        return inputs
