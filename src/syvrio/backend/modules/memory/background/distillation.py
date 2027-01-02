"""按来源逐步提炼会话，每条用户原始消息单独提交。"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import replace
from threading import Event

from syvrio.backend.modules.memory.models import JobKey, MemoryDraft, Result, Review
from syvrio.backend.modules.memory.repo.jobs import job_key, read_job, save_job
from syvrio.backend.modules.sessions import SessionGateway

from ....infra.observability.diagnostics import record_event
from ....infra.persistence.database import DatabaseError, transaction
from ..prompts import DISTILL_PROMPT as PROMPT
from ..prompts import DISTILL_REVIEW_PROMPT as REVIEW_PROMPT
from ..repo.store import normalize_text
from ..service.extractor import grounded_context, split_chunks
from .model import (
    _RequestBudget,
    ask,
    encode_payload,
    fitting_parts,
    source_calendar,
    verification_scope,
)


def request(sessions: SessionGateway, session_id: str, through: str | None) -> None:
    with transaction(sessions.paths):
        target = sessions.pending_target(session_id, through)
        if target is None:
            return
        path = job_key(sessions.paths, "distillation", session_id)
        old = read_job(path)
        if old:
            previous = sessions.pending_target(session_id, old["through"])
            if previous is not None and previous["seq"] >= target["seq"]:
                return
        job = {"id": session_id, "through": target["message_id"]}
        if old:
            job = {**old, **job}
        save_job(path, job)


def _review_batches(references: dict, draft: MemoryDraft, budget: _RequestBudget) -> Iterator[dict]:
    candidate = draft.model_dump(exclude_none=True)

    def payload(rows: list[dict]) -> dict:
        return {"candidate": candidate, "evidence": rows}

    batch: list[dict] = []
    for group, rows in references.items():
        for index, row in enumerate(rows):
            content = row if isinstance(row, str) else encode_payload(row)
            record = {"group": group, "index": index, "content": content}
            if budget.fits(REVIEW_PROMPT, payload([*batch, record])):
                batch.append(record)
                continue
            if batch:
                yield payload(batch)
                batch = []
            # 大多数事实整条进入一批。单条也放不下时，后续片段仍带同一个来源位置。
            for part in fitting_parts(
                content,
                lambda text, ref=record: budget.fits(
                    REVIEW_PROMPT, payload([{**ref, "content": text}])
                ),
            ):
                if part == content:
                    batch.append(record)
                else:
                    yield payload([{**record, "content": part}])
    if batch:
        yield payload(batch)


def process(
    service, sessions: SessionGateway, path: JobKey, busy: Callable[[str], bool], stop: Event
) -> bool:
    """会话或证据正在变化而需要推迟处理时，返回 False。"""
    with transaction(service.paths, write=False):
        job = read_job(path)
        if not job:
            return True
        session_id = job["id"]
        source = sessions.first_pending(session_id, job["through"])
        if source is not None:
            if busy(session_id) or stop.is_set():
                return False
            version = service.store.revision()
            already = [
                fact.as_recall().model_dump(exclude_none=True)
                for fact in service.store.entries_from_message(session_id, source["id"])
            ]
    if source is None:
        with transaction(service.paths):
            if (
                read_job(path) != job
                or sessions.first_pending(session_id, job["through"]) is not None
            ):
                return False
            save_job(path, None)
        return True
    proposed: list[MemoryDraft] = []
    text = source["content"]
    settings = replace(
        service.config,
        llm=replace(service.config.llm),
        chat=replace(service.config.chat),
        distillation=replace(service.config.distillation),
        background=replace(service.config.background),
    )
    budget = _RequestBudget.for_task(settings, Result)

    existing_topics = service.topic_catalog()

    def source_payload(part):
        return {
            "source_text": part,
            "recorded_at": source["at"],
            **source_calendar(source, part),
            "existing_topics": existing_topics,
            "recalled": [],
            "already_saved": [],
            "earlier": [],
        }

    for chunk in split_chunks(text, max_chars=settings.distillation.chunk_max_chars):
        for part in fitting_parts(chunk, lambda s: budget.fits(PROMPT, source_payload(s))):
            if stop.is_set() or busy(session_id):
                return False
            base = source_payload(part)
            recalled = service.recall(part, limit=settings.chat.recall_limit)
            references = {
                "recalled": [
                    r.model_dump(
                        include={"id", "text", "topic", "status", "context"}, exclude_none=True
                    )
                    for r in recalled
                ],
                "already_saved": already,
                "earlier": [draft.text for draft in proposed],
            }
            payload = {**base, **references}
            with verification_scope(service.paths):
                if budget.fits(PROMPT, payload):
                    proposed.extend(ask(settings, PROMPT, payload, Result).memories)
                    continue

                # 原话优先完整提炼；其他证据放不下时按批复核候选，避免遗漏靠后的冲突事实。
                candidates = ask(settings, PROMPT, base, Result).memories
                for draft in candidates:
                    for review_input in _review_batches(references, draft, budget):
                        if stop.is_set() or busy(session_id):
                            return False
                        review = ask(settings, REVIEW_PROMPT, review_input, Review)
                        if review.exclude:
                            break
                    else:
                        proposed.append(draft)
    # 模型提案的重复检查复用召回快照；提交时再核对版本。
    known = (
        {normalize_text(fact.text) for fact in service.store.snapshot().records}
        if proposed
        else set()
    )
    with transaction(service.paths):
        latest_job = read_job(path)
        if not latest_job:
            return True
        if stop.is_set() or busy(session_id):
            return False
        if sessions.first_pending(session_id, latest_job["through"]) != source:
            return False
        if service.store.revision() != version:
            # 生成期间其他路径写入了新记忆：仍然保留 LLM 提案，重建最新去重集后再落盘。
            known = {normalize_text(fact.text) for fact in service.store.snapshot().records}
        for draft in proposed:
            key = normalize_text(draft.text)
            if key not in known:
                verified = draft.model_copy(
                    update={"context": grounded_context(draft.context, text)}
                )
                try:
                    service.add(verified, session_id=session_id, message_id=source["id"])
                except (sqlite3.Error, DatabaseError, OSError):
                    raise
                except Exception as exc:  # noqa: BLE001 - 单条草稿校验/业务失败不能回滚整条消息
                    record_event("distillation.draft_skipped", exc)
                    continue
                known.add(key)
        sessions.advance_distilled(session_id, source["id"])
        if not sessions.has_pending_through(session_id, latest_job["through"]):
            save_job(path, None)
        elif any(
            field in latest_job for field in ("failures", "retry_at", "error", "message", "state")
        ):
            cleaned = {
                k: v
                for k, v in latest_job.items()
                if k not in {"failures", "retry_at", "error", "message", "state"}
            }
            save_job(path, cleaned)
        return True
