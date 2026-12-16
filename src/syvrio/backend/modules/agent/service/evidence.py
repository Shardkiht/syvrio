"""将拟写入的内容与后续模型请求实际核对过的事实关联。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable

from syvrio.backend.modules.agent.models import ReviewedEvidence
from syvrio.backend.modules.memory import MemoryService, pending_view
from syvrio.backend.modules.sessions import Session

from ....shared.errors import SyvrioError


def emotion_sources(session: Session, message_id: str) -> list[str]:
    """仅使用当前用户的原话，以及为该消息实际返回的文件页。"""
    pages = []
    for row in reversed(session.active_records()):
        if row.get("type") == "message" and row.get("role") == "user":
            if row.get("id") == message_id:
                return [row["content"], *pages]
            break
        if row.get("type") == "tool" and row.get("name") == "read_file" and row.get("ok") is True:
            try:
                page = json.loads(row["content"])
            except (ValueError, KeyError, TypeError):
                continue
            if isinstance(page, dict) and isinstance(page.get("text"), str):
                pages.append(page["text"])
    return []


class ProposalError(SyvrioError, ValueError):
    pass


class RecallContext:
    """强制写前 Recall 门禁：未审阅证据的写入先返回相关记忆，审阅后再次调用直接落盘。"""

    def __init__(self, service: MemoryService, *, session_id: str | None = None):
        self.service = service
        self._session_id = session_id
        self.model_round = 0
        self.generation = 0
        self.reviewed: ReviewedEvidence | None = None
        self._committed: dict[tuple[str, str], dict] = {}
        # 本会话已通过上下文展示给模型的记忆版本：{entry_id: revision}。
        self._session_shown: dict[str, int] = {}

    def seed_session_memories(self, session_id: str, entries: list) -> None:
        self._session_id = session_id
        self._session_shown = {entry.id: entry.revision for entry in entries}

    def begin_model_request(self) -> None:
        self.model_round += 1

    def invalidate(self, *, new_message: bool = False) -> None:
        self.generation += 1
        self.reviewed = None
        if new_message:
            self._committed.clear()

    def _record_session_memory(self, receipt: dict) -> None:
        memory = receipt.get("memory")
        if (
            self._session_id is not None
            and isinstance(memory, dict)
            and isinstance(memory.get("id"), str)
            and isinstance(memory.get("revision"), int)
        ):
            self._session_shown[memory["id"]] = memory["revision"]

    def _matches_reviewed(
        self,
        prior: ReviewedEvidence,
        operation: str,
        target_id: str | None,
        token: str,
        include_pending: bool,
    ) -> bool:
        if prior.generation != self.generation or prior.model_round >= self.model_round:
            return False
        if include_pending and not prior.include_pending:
            return False
        if (
            prior.operation == operation
            and prior.target_id == target_id
            and prior.payload_hash == token
        ):
            return True
        # 看完 Recall 证据后，允许完善新增草稿内容或直接改用目标变更工具合并到已展示的事实。
        if operation in {"memorize", "create_pending"} and prior.operation in {
            "memorize",
            "create_pending",
        }:
            return True
        if target_id is not None and target_id in prior.reviewed_ids:
            return True
        return False

    def run(
        self,
        operation: str,
        payload: dict,
        query: str | Callable[[], str],
        write: Callable[[], dict],
        *,
        target_id: str | None = None,
        include_pending: bool = False,
        related_ids: tuple[str, ...] = (),
        additional_queries: tuple[str, ...] = (),
    ) -> dict:
        serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        draft_key = (operation, serialized)
        if draft_key in self._committed:
            return self._committed[draft_key]
        token = hashlib.sha256(serialized.encode()).hexdigest()
        service = self.service
        # 本会话产生的记忆已随本轮上下文展示给模型：若期间未被外部改动，correct 直接一步落盘。
        if (
            operation == "correct"
            and target_id is not None
            and self._session_id is not None
            and target_id in self._session_shown
        ):
            shown_rev = self._session_shown[target_id]
            with service.work.write():
                current = service.store.find(target_id)
                if (
                    current is not None
                    and current.source_session_id == self._session_id
                    and current.revision == shown_rev
                ):
                    self.reviewed = None
                    receipt = write()
                    self._committed[draft_key] = receipt
                    self._record_session_memory(receipt)
                    return receipt
        prior = self.reviewed
        if prior is not None and self._matches_reviewed(
            prior, operation, target_id, token, include_pending
        ):
            with service.work.write():
                version = service.evidence_version(include_pending=prior.include_pending)
                if prior.version == version:
                    self.reviewed = None
                    receipt = write()
                    self._committed[draft_key] = receipt
                    self._record_session_memory(receipt)
                    return receipt
        self.reviewed = None
        version, result = self.read_evidence(
            query, target_id, include_pending, related_ids, additional_queries
        )
        reviewed_ids = frozenset(
            item["id"] for item in result.get("results", ()) if isinstance(item.get("id"), str)
        )
        self.reviewed = ReviewedEvidence(
            operation,
            target_id,
            token,
            version,
            self.generation,
            self.model_round,
            reviewed_ids=reviewed_ids,
            include_pending=include_pending,
        )
        return {
            **result,
            "status": "review_required",
            "instruction": (
                "Review the recalled facts, pending items, and existing_topics. If already covered or incomplete, "
                "stop without writing; if supplementing an existing fact, call correct with its ID; "
                "otherwise reuse a matching topic from existing_topics when applicable and call the write tool again to commit."
            ),
        }

    def read_evidence(
        self,
        query: str | Callable[[], str],
        target_id: str | None,
        include_pending: bool,
        related_ids: tuple[str, ...],
        additional_queries: tuple[str, ...] = (),
    ) -> tuple[tuple, dict]:
        service = self.service
        version = service.evidence_version(include_pending=include_pending)
        # 调用远程嵌入服务时释放 Vault 写锁。只有检索结果与直接引用的记录
        # 来自同一版本时，才登记证据。
        for _ in range(3):
            primary = query() if callable(query) else query
            facts = [
                item
                for question in dict.fromkeys((primary, *additional_queries))
                for item in service.recall(question)
            ]
            with service.work.read():
                now = service.evidence_version(include_pending=include_pending)
                if now != version:
                    version = now
                    continue
                by_id = {fact.id: fact for fact in facts}
                for key in dict.fromkeys(([target_id] if target_id else []) + list(related_ids)):
                    entry = service.store.find(key)
                    if entry is None:
                        raise ValueError(f"Referenced memory does not exist: {key}")
                    by_id[key] = entry.as_recall()
                result = {
                    "results": [entry.model_dump(exclude_none=True) for entry in by_id.values()],
                }
                if include_pending:
                    result["pending"] = [pending_view(item) for item in service.pending()]
                    result["existing_topics"] = service.topic_catalog()
                return version, result
        raise ProposalError("The facts changed during recall. Request fresh evidence.")
