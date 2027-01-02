"""用户改写并确认待审事实后，补全一次缺少的上下文。"""

from __future__ import annotations

import json
from threading import Event

from pydantic import ValidationError

from syvrio.backend.modules.memory.models import JobKey, MemoryContext, MemoryUpdate
from syvrio.backend.modules.memory.repo.jobs import read_job, save_job

from ....infra.observability.diagnostics import record_event
from ....infra.persistence.database import transaction
from ..prompts import CONTEXT_FILL_PROMPT as PROMPT
from ..repo.inference import source_version
from ..service.extractor import grounded_context
from .model import ask, source_calendar, verification_scope


def _missing(existing: dict, proposed: dict) -> dict:
    result = {}
    for key, value in proposed.items():
        if isinstance(value, dict):
            children = _missing(existing.get(key) or {}, value)
            if children:
                result[key] = children
        elif existing.get(key) is None:
            result[key] = value
    return result


def fill(service, path: JobKey, stop: Event) -> None:
    with transaction(service.paths):
        job = read_job(path)
        if job is None:
            return
        entry = service.store.find(job["id"])
        if entry is None or entry.status != "active" or source_version(entry) != job["version"]:
            save_job(path, None)
            return
    if stop.is_set():
        return
    if "context" not in job:
        try:
            source = service.read_memory_source(entry.id)
            message = source["message"] if source.get("status") == "found" else {}
        except (OSError, KeyError, ValueError) as exc:
            record_event("catchup.failed", exc)
            message = {}
        payload = {
            "confirmed_fact": entry.text,
            "topic": entry.as_recall().topic,
            "source": message,
            **source_calendar(message, entry.text + " " + str(message.get("content", ""))),
        }
        try:
            with verification_scope(service.paths):
                context = ask(service.config, PROMPT, payload, MemoryContext)
        except (ValidationError, json.JSONDecodeError) as exc:
            # 仅模型响应格式不可恢复时降级跳过；网络/超时/限流等瞬时错误上抛走退避重试。
            record_event("catchup.failed", exc)
            context = MemoryContext()
        grounded = grounded_context(context, entry.text, str(message.get("content", "")))
        suggested = grounded.model_dump(exclude_none=True) if grounded else {}
        with transaction(service.paths):
            if stop.is_set() or read_job(path) != job:
                return
            # 补丁写盘失败时，重试复用已取得的这份模型响应。
            job = {**job, "context": suggested}
            save_job(path, job)
    if stop.is_set():
        return
    try:
        with transaction(service.paths):
            if read_job(path) != job:
                return
            current = service.store.find(job["id"])
            if current and current.status == "active" and source_version(current) == job["version"]:
                present = current.context.model_dump(exclude_none=True) if current.context else {}
                additions = _missing(present, job["context"])
                if additions:
                    update = MemoryUpdate(
                        id=entry.id, context=MemoryContext.model_validate(additions)
                    )
                    service.apply(updates=[update])
            save_job(path, None)
    except ValueError as exc:
        # 上下文格式错误或冲突时，保留已经确认的事实。
        record_event("catchup.failed", exc)
        with transaction(service.paths):
            if read_job(path) == job:
                save_job(path, None)
