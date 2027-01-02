"""会话与持久化相关的领域数据类：会话、附件、附件策略、历史窗口、回执与修订。"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from syvrio.backend.infra.base.tokens import estimate_tokens

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

__all__ = [
    "SESSION_ID_RE",
    "SessionState",
    "DeliveryReceipt",
    "HistoryRevision",
    "HistoryWindow",
    "Session",
]


@dataclass
class Session:
    id: str
    started_at: str
    records: list[dict] = field(default_factory=list)

    def active_records(self, *, include_failures: bool = False) -> list[dict]:
        """按 undo 与 select_attempt 事件投影有效会话；撤销同时令其后的摘要失效。"""
        active: list[dict] = []
        active_attempt: dict[str, str] = {}
        seen_attempts: dict[str, set[str]] = {}
        buckets: dict[tuple[str, str], list[dict]] = {}

        def _visible_output(item: dict) -> bool:
            kind = item.get("type")
            return kind in ("assistant", "tool") or (include_failures and kind == "turn_failed")

        def _remove_turn_outputs(root: str) -> None:
            active[:] = [
                item
                for item in active
                if not (
                    item.get("turn_root") == root
                    and item.get("attempt_id")
                    and item.get("type") in ("assistant", "tool", "turn_failed")
                )
            ]

        def _turn_insert_pos(root: str) -> int | None:
            pos: int | None = None
            for idx, item in enumerate(active):
                if (
                    item.get("type") == "message"
                    and item.get("role") == "user"
                    and (item.get("id") == root or item.get("turn_root") == root)
                ):
                    pos = idx + 1
            return pos

        def _clear_turn_state(root: str) -> None:
            seen = seen_attempts.pop(root, ())
            for aid in seen:
                buckets.pop((root, aid), None)
            active_attempt.pop(root, None)

        for record in self.records:
            record_type = record.get("type")
            if record_type == "undo":
                target_id = record.get("message_id")
                target = next(
                    (
                        index
                        for index, item in enumerate(active)
                        if item.get("id") == target_id
                        and item.get("type") == "message"
                        and item.get("role") == "user"
                    ),
                    None,
                )
                if target is not None:
                    removed_roots: set[str] = set()
                    for item in active[target:]:
                        if item.get("turn_root"):
                            removed_roots.add(str(item["turn_root"]))
                        if (
                            item.get("type") == "message"
                            and item.get("role") == "user"
                            and item.get("id")
                        ):
                            removed_roots.add(str(item["id"]))
                    del active[target:]
                    for root in removed_roots:
                        _clear_turn_state(root)
            elif record_type == "select_attempt":
                root = record.get("turn_root")
                aid = record.get("attempt_id")
                if isinstance(root, str) and root and isinstance(aid, str) and aid:
                    active_attempt[root] = aid
                    seen_attempts.setdefault(root, set()).add(aid)
                    _remove_turn_outputs(root)
                    pos = _turn_insert_pos(root)
                    if pos is not None:
                        selected_items = [
                            item for item in buckets.get((root, aid), ()) if _visible_output(item)
                        ]
                        if selected_items:
                            active[pos:pos] = selected_items
            elif record_type in ("assistant", "tool", "turn_failed"):
                root = record.get("turn_root")
                aid = record.get("attempt_id")
                if isinstance(root, str) and root and isinstance(aid, str) and aid:
                    seen = seen_attempts.setdefault(root, set())
                    is_new_attempt = aid not in seen
                    seen.add(aid)
                    buckets.setdefault((root, aid), []).append(record)
                    if root not in active_attempt or (
                        is_new_attempt and active_attempt[root] != aid
                    ):
                        active_attempt[root] = aid
                        _remove_turn_outputs(root)
                    if active_attempt.get(root) == aid and _visible_output(record):
                        active.append(record)
                elif record_type in ("assistant", "tool") or include_failures:
                    active.append(record)
            elif record_type in ("message", "summary"):
                active.append(record)
        return active

    @property
    def messages(self) -> list[dict]:
        return [record for record in self.active_records() if record.get("type") == "message"]

    def latest_turn_inputs(self) -> list[dict]:
        """原始用户输入以及同一回合中依次插入的消息。"""
        users = [record for record in self.messages if record.get("role") == "user"]
        if not users:
            return []
        index = len(users) - 1
        root = users[index].get("turn_root") or users[index]["id"]
        while (
            index > 0 and users[index].get("id") != root and users[index].get("turn_root") == root
        ):
            index -= 1
        return users[index:] if users[index].get("id") == root else []

    @property
    def updated_at(self) -> str:
        stamps = [record["at"] for record in self.records if record.get("at")]
        return stamps[-1] if stamps else self.started_at

    @property
    def last_message_at(self) -> str:
        """最后一条有效消息的时间；重命名/摘要/沉淀等控制记录不得改变会话顺序。"""
        for record in reversed(self.active_records()):
            if record.get("type") == "message" and record.get("at"):
                return str(record["at"])
        return self.started_at

    def user_texts(self) -> list[str]:
        return [
            record["content"]
            for record in self.active_records()
            if record.get("type") == "message" and record.get("role") == "user"
        ]

    def last_user_message_id(self) -> str | None:
        for record in reversed(self.active_records()):
            if record.get("type") == "message" and record.get("role") == "user":
                return record.get("id")
        return None

    def saved_title(self) -> str:
        answer_key = None
        for record in reversed(self.records):
            if record.get("type") != "title" or not record.get("title"):
                continue
            if record.get("source") == "llm":
                if answer_key is None:
                    pair = self.title_exchange()
                    answer_key = pair[1]["id"] if pair else ""
                if answer_key != record.get("answer_id"):
                    continue
            return record["title"]
        return ""

    def title(self, width: int | None = None) -> str:
        return (self.saved_title() or "Untitled session")[:width]

    def title_exchange(self) -> tuple[dict, dict] | None:
        """首次完整问答，不计入已撤回、中断或仅有工具输出的回合。"""
        return first_title_exchange(self.active_records())

    def latest_summary(self) -> dict | None:
        for record in reversed(self.active_records()):
            if record.get("type") == "summary":
                return record
        return None

    def summary_text(self) -> str:
        summary = self.latest_summary()
        return summary.get("content", "") if summary else ""

    def covered_records(self) -> int:
        summary = self.latest_summary()
        return int(summary.get("covered_records", 0)) if summary else 0

    def records_after_summary(self) -> list[dict]:
        active_ids = {id(record) for record in self.active_records()}
        return [
            record
            for record in self.records[self.covered_records() :]
            if id(record) in active_ids and record.get("type") in ("message", "assistant", "tool")
        ]

    def needs_consolidation(self) -> bool:
        """以沉淀游标为准：游标后还有用户消息就需要补记。

        正常退出/补记成功会推进游标；异常退出、抽取失败或恢复后再次崩溃时
        游标不动，因此不依赖 closed/consolidated 标记的历史顺序。
        """
        return bool(self.user_texts_after_distilled())

    def user_texts_after_summary(self) -> list[str]:
        return [
            record["content"]
            for record in self.records_after_summary()
            if record.get("type") == "message" and record.get("role") == "user"
        ]

    def undistilled_messages(self) -> list[dict]:
        positions = {
            record["id"]: index for index, record in enumerate(self.records) if record.get("id")
        }
        covered = 0
        distilled_ids: set[str] = set()
        # 沉淀是不可由 undo 撤回的写入结果，确认信息须读取原始流而非有效会话投影。
        for record in self.records:
            if record.get("type") == "distilled":
                covered = max(covered, positions.get(record.get("up_to"), -1) + 1)
            elif record.get("type") == "summary":
                distilled_ids.update(record["distilled_ids"])
        active_ids = {id(record) for record in self.active_records()}
        return [
            record
            for record in self.records[covered:]
            if id(record) in active_ids
            and record.get("type") == "message"
            and record.get("role") == "user"
            and record.get("id") not in distilled_ids
        ]

    def user_texts_after_distilled(self) -> list[str]:
        return [record["content"] for record in self.undistilled_messages()]

    def estimated_tokens(self) -> int:
        return sum(
            estimate_tokens(str(record.get("content") or ""))
            for record in self.active_records()
            if record.get("type") in ("message", "assistant", "summary")
        )


@dataclass
class HistoryWindow:
    id: str
    title: str
    summary: str | None
    records: list[dict]
    earlier_cursor: int | None
    attempts: dict[str, dict] = field(default_factory=dict)


@dataclass(frozen=True)
class DeliveryReceipt:
    request_digest: str
    instance: str
    session_id: str | None
    turn_id: int | None


@dataclass(frozen=True)
class HistoryRevision:
    session_id: str
    revision: int


def first_title_exchange(records: Iterable[dict]) -> tuple[dict, dict] | None:
    user = answer = None
    for item in records:
        kind = item.get("type")
        if kind == "message" and item.get("role") == "user":
            if not item.get("turn_root") or item.get("turn_root") == item.get("id"):
                if user and answer:
                    return user, answer
                user = item
            answer = None
        elif user and kind == "assistant":
            answer = (
                item
                if not item.get("interrupted")
                and not item.get("tool_calls")
                and (item.get("content") or "").strip()
                else None
            )
    return (user, answer) if user and answer else None


@dataclass(frozen=True)
class SessionState:
    session: Session
    version: int
    history_revision: HistoryRevision
