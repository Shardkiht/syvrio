"""会话事件的投影与呈现，独立于存储和客户端。"""

from __future__ import annotations

import secrets
from datetime import date
from typing import Any

from syvrio.backend.infra.base.time import (
    format_prompt_timestamp,
    parse_timestamp,
    serialize_timestamp,
    utc_now,
    utc_timestamp,
)


def now_iso() -> str:
    return utc_timestamp()


def new_message_id() -> str:
    stamp = utc_now()
    return f"m-{stamp:%Y%m%d-%H%M%S}-{secrets.token_hex(4)}"


def new_attempt_id() -> str:
    stamp = utc_now()
    return f"a-{stamp:%Y%m%d-%H%M%S}-{secrets.token_hex(4)}"


def validate_record(record: Any) -> None:
    # JSON 语法正确的完整记录仍可能不是有效的会话数据。
    # 不能把它误判为尾部写入中断，也不能强制转换历史数据。
    if not isinstance(record, dict) or not isinstance(record.get("type"), str):
        raise ValueError("Session record must be an object with a string type")
    for key in ("id", "at", "started_at", "title", "role", "up_to", "turn_root", "attempt_id"):
        if key in record and not isinstance(record[key], str):
            raise ValueError(f"Invalid session field: {key}")
    if record["type"] == "select_attempt" and (
        not record.get("turn_root") or not record.get("attempt_id")
    ):
        raise ValueError("Invalid select_attempt record")
    if "original_local_date" in record:
        local = record["original_local_date"]
        if not isinstance(local, str) or date.fromisoformat(local).isoformat() != local:
            raise ValueError("Invalid original message calendar date.")
    for key in ("at", "started_at"):
        if record.get(key):
            record[key] = serialize_timestamp(parse_timestamp(record[key]))
    if record["type"] in {"message", "assistant"} and not record.get("id"):
        raise ValueError("Missing session message ID")
    if record["type"] == "message" and record.get("role") != "user":
        raise ValueError("Invalid session message role")
    if record["type"] == "summary" and "distilled_ids" not in record:
        raise ValueError("Missing session distilled IDs")
    if "content" in record and not isinstance(record["content"], str):
        if record["type"] != "assistant" or record["content"] is not None:
            raise ValueError("Invalid session content")
    if record["type"] == "message" and "content" not in record:
        raise ValueError("Missing session message content")
    if "covered_records" in record:
        count = record["covered_records"]
        if type(count) is not int or count < 0:
            raise ValueError("Invalid session summary boundary")
    if "distilled_ids" in record:
        ids = record["distilled_ids"]
        if not isinstance(ids, list) or any(not isinstance(item, str) for item in ids):
            raise ValueError("Invalid session distilled IDs")
    calls = record.get("tool_calls")
    if calls is not None and (
        not isinstance(calls, list)
        or any(
            not isinstance(call, dict) or not isinstance(call.get("name", ""), str)
            for call in calls
        )
    ):
        raise ValueError("Invalid session tool calls")


def record_label(record: dict) -> str:
    record_type = record.get("type")
    if record_type == "message":
        at = record.get("at")
        if at and record.get("role", "user") == "user":
            try:
                return f"用户 {format_prompt_timestamp(at)}：{record.get('content', '')}"
            except ValueError:
                pass
        return f"用户：{record.get('content', '')}"
    if record_type == "assistant":
        content = (record.get("content") or "").strip()
        tools = [call.get("name", "") for call in record.get("tool_calls") or []]
        suffix = f"（调用工具：{', '.join(tools)}）" if tools else ""
        return f"助手：{content}{suffix}"
    if record_type == "tool":
        return f"工具 {record.get('name')}：{record.get('content', '')}"
    if record_type == "summary":
        return f"此前摘要：{record.get('content', '')}"
    return ""


def transcript(records: list[dict]) -> str:
    return "\n".join(label for label in map(record_label, records) if label)
