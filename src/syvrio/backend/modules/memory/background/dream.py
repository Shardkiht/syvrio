"""先生成完整画像，再分批提出新推断，支持从检查点继续。"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from threading import Event, Lock

from syvrio.backend.infra.base.time import utc_timestamp
from syvrio.backend.infra.base.tokens import estimate_tokens
from syvrio.backend.modules.memory.models import ProfileSummaryResponse, ReflectionResponse

from ....infra.llm.catalog import effective_context_window
from ....infra.observability.diagnostics import record_event
from ....infra.persistence.database import DatabaseError
from ..prompts import DREAM_INFER_PROMPT as INFER
from ..prompts import DREAM_PROFILE_PROMPT as PROFILE
from ..repo.jobs import job_key, read_job, save_job
from .model import (
    MESSAGE_OVERHEAD,
    DreamOutputTruncated,
    ask,
    encode_payload,
    failure_message,
    verification_scope,
)


def _fingerprint(rows: list[dict]) -> str:
    data = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _state(service, commit=None):
    with service.work.read():
        if commit is None:
            commit = service.store.evidence_commit()
        facts = service.store.facts_at(commit)
        inferences = service.inferences.all(at=commit)
    confirmed = sorted(
        (
            i.model_dump(include={"id", "text", "source_ids", "kind", "status"})
            for i in inferences
            if i.status == "confirmed"
        ),
        key=lambda row: row["id"],
    )
    fact_rows = [{k: v for k, v in row.items() if k != "topic"} for row in facts]
    return facts, confirmed, inferences, _fingerprint(fact_rows + confirmed)


def _largest_prefix(length: int, fits: Callable[[int], bool]) -> int:
    low, high = 0, length
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    return low


def _next_batch(
    evidence: list[dict],
    cursor: list[int],
    prompt: str,
    payload: Callable[[list[dict]], dict],
    input_budget: int,
) -> tuple[list[dict], list[int]]:
    index, offset = cursor
    rows = evidence[index:]
    if not rows:
        return [], cursor
    if offset:
        rows[0] = {**rows[0], "text": rows[0]["text"][offset:]}

    def fits(candidate):
        return estimate_tokens(prompt + encode_payload(payload(candidate))) <= input_budget

    if fits(rows):
        return rows, [len(evidence), 0]
    count = _largest_prefix(len(rows) - 1, lambda n: fits(rows[:n]))
    if count:
        return rows[:count], [index + count, 0]

    # 超长的单条记录从字符边界继续处理，并沿用同一来源 ID。
    row = rows[0]
    text = row["text"]
    end = _largest_prefix(len(text), lambda n: fits([{**row, "text": text[:n]}]))
    if not end:
        raise ValueError("Dream context window is too small for the prompt and source metadata.")
    return [{**row, "text": text[:end]}], [index, offset + end]


class Dream:
    def __init__(self, service):
        self.service = service
        self.paths = service.paths
        self.path = job_key(self.paths, "dream", "job")
        self._active_lock = Lock()
        self._evidence_cache = None
        self._active_request: tuple[str, int, int] | None = None

    def status(self, *, live: bool = False) -> dict:
        job = read_job(self.path) or {"state": "idle"}
        with self._active_lock:
            if (
                live
                and job["state"] == "queued"
                and self._active_request
                == (job.get("id"), job.get("generation"), job.get("requests"))
            ):
                job["state"] = "running"
            return {k: v for k, v in job.items() if k not in {"partial", "version", "cursor"}}

    def _generate(self, job, config, prompt, payload, schema):
        # 只有预留该请求的常驻服务可以将其报告为运行中。
        request = (job["id"], job["generation"], job["requests"])
        with self._active_lock:
            self._active_request = request
        try:
            with verification_scope(self.service.paths):
                return ask(config, prompt, payload, schema)
        finally:
            with self._active_lock:
                if self._active_request == request:
                    self._active_request = None

    def request(self, *, retry_now: bool = False, fresh: bool = False) -> str:
        max_requests = self.service.config.chat.default_budget
        with self.service.work.write():
            job = read_job(self.path) or {}
            if not fresh and job.get("state") == "queued":
                # 检查点已到期或正在处理时，逐字节保留原文件。
                if retry_now and job.get("retry_at", 0) > time.time():
                    job["retry_at"] = 0
                    save_job(self.path, job)
                return job["id"]
            if not fresh and job.get("state") == "paused" and not max_requests:
                return job["id"]
            if fresh or job.get("state") not in {"paused", "failed"}:
                commit = self.service.store.evidence_commit()
                facts, confirmed, _, _ = self._evidence(commit)
                profile_total = len(facts) + len(confirmed)
                generation = job.get("generation", 0)
                job = {
                    "id": secrets.token_hex(12),
                    "generation": generation,
                    "phase": "profile",
                    "batch": 0,
                    "cursor": [0, 0],
                    "phase_done": 0,
                    "phase_total": profile_total,
                    "items_done": 0,
                    "items_total": profile_total + len(facts),
                    "requests": 0,
                    "proposed": 0,
                    "evidence_commit": commit,
                    "version": "",
                    "partial": "",
                }
            job.update(
                state="queued" if max_requests else "paused",
                remaining_requests=max_requests,
                generation=job.get("generation", 0) + 1,
                updated_at=utc_timestamp(),
                retry_at=0,
                failures=0,
            )
            job.pop("error", None)
            job.pop("message", None)
            save_job(self.path, job)
            return job["id"]

    def due(self) -> bool:
        job = self.status()
        return job["state"] == "queued" and job.get("retry_at", 0) <= time.time()

    def resume_due(self, now: float | None = None) -> bool:
        """同周期内中断（失败或预算耗尽暂停）后，满续跑间隔自动从断点继续。"""
        if not self.service.config.chat.default_budget:
            return False
        job = self.status()
        if job.get("state") not in {"failed", "paused"}:
            return False
        if job.get("state") == "paused" and job.get("error") == "DreamOutputTruncated":
            return False
        updated_at = job.get("updated_at")
        if not updated_at:
            return False
        try:
            elapsed = (time.time() if now is None else now) - datetime.fromisoformat(
                updated_at
            ).timestamp()
        except ValueError:
            return False
        return elapsed >= max(60.0, self.service.config.dream.resume_interval_hours * 3600)

    def current_evidence_fingerprint(self) -> str:
        return _state(self.service)[3]

    def request_if_needed(self, evidence_fingerprint: str, *, fresh: bool = False) -> None:
        """调度器已在当前写事务中复核证据版本，按最新任务和画像状态决定是否入队。"""
        job = read_job(self.path) or {}
        if job.get("state") == "queued":
            return
        metadata = self.service.profile.metadata() or {}
        if (
            job.get("state") in {"paused", "failed"}
            or evidence_fingerprint != metadata.get("version")
            or not self.service.profile.read_text()
        ):
            self.request(fresh=fresh)

    def _evidence(self, commit):
        cached = self._evidence_cache
        if cached is None or cached[0] != commit:
            cached = (commit, _state(self.service, commit))
            self._evidence_cache = cached
        return cached[1]

    def step(self, stop: Event) -> None:
        """执行一次模型请求，随后原子地发布结果或保存检查点。"""
        with self.service.work.read():
            checkpoint = read_job(self.path)
            if not checkpoint or checkpoint["state"] != "queued" or stop.is_set():
                return
        commit = checkpoint["evidence_commit"]
        facts, confirmed, existing, version = self._evidence(commit)
        job = dict(checkpoint)
        # 规划和发送使用同一快照，即使用户在请求期间切换了模型。
        settings = self.service.config
        config = replace(
            settings,
            llm=replace(settings.llm),
            dream=replace(settings.dream),
            background=replace(settings.background),
        )
        window = effective_context_window(config.llm, config.dream.context_window)
        model = config.llm.litellm_model()
        job["version"] = version
        if job.get("model") != model:
            job.update(model=model, failures=0, retry_at=0)
            job.pop("error", None)
            job.pop("message", None)
        job["window"] = window
        phase = job["phase"]
        profile_total = len(facts) + len(confirmed)
        total_items = profile_total + len(facts)
        if phase == "profile":
            evidence = facts + confirmed
            prompt = PROFILE
            max_items = config.dream.profile_batch_items
            token_cap = config.dream.profile_batch_tokens
        else:
            # 推断阶段按主题聚类，让同一主题的相关事实尽量落在同一批里以便跨事实归纳。
            evidence = sorted(facts, key=lambda row: (row.get("topic") or "", row.get("id") or ""))
            prompt = INFER
            max_items = config.dream.infer_batch_items
            token_cap = config.dream.infer_batch_tokens

        def payload(batch):
            if phase == "profile":
                return {"draft": job["partial"], "evidence": batch}
            ids = {row["id"] for row in batch}
            return {
                "facts": batch,
                "known": [i.text for i in existing if ids.intersection(i.source_ids)],
            }

        reserve = max(256, min(16_000, window // 4))
        capped = evidence[: job["cursor"][0] + max_items]
        rows, next_cursor = _next_batch(
            capped,
            job["cursor"],
            prompt,
            payload,
            min(window - MESSAGE_OVERHEAD - reserve, token_cap),
        )
        request_payload = payload(rows)
        # 检查点仍归本次任务时才预留预算，证据提交号固定至整轮结束。
        with self.service.work.write():
            if stop.is_set() or read_job(self.path) != checkpoint:
                return
            if rows:
                if job["remaining_requests"] == 0:
                    job.update(state="paused", updated_at=utc_timestamp())
                    save_job(self.path, job)
                    return
                # 发送前先预留，失败、中断或过期的调用仍计入预算。
                job["requests"] += 1
                job["remaining_requests"] -= 1
            job["phase_total"] = len(evidence)
            job["items_total"] = total_items
            job["items_done"] = (0 if phase == "profile" else profile_total) + min(
                job["cursor"][0], len(evidence)
            )
            save_job(self.path, job)
        if phase == "profile":
            profile = (
                self._generate(
                    job,
                    config,
                    PROFILE,
                    request_payload,
                    ProfileSummaryResponse,
                ).summary
                if rows
                else ""
            )
            proposals = []
        else:
            ids = {row["id"] for row in rows}
            proposals = (
                self._generate(job, config, INFER, request_payload, ReflectionResponse).proposals
                if rows
                else []
            )
            if proposals:
                valid = [p for p in proposals if set(p.source_ids).issubset(ids)]
                if not valid:
                    raise ValueError("Dream proposed evidence outside its source batch.")
                proposals = valid
        with self.service.work.write():
            if stop.is_set() or read_job(self.path) != job:
                return
            job["batch"] += 1
            job["cursor"] = next_cursor
            done_in_phase = min(next_cursor[0], len(evidence))
            job["phase_done"] = done_in_phase
            job["phase_total"] = len(evidence)
            job["items_total"] = total_items
            job["items_done"] = (0 if phase == "profile" else profile_total) + done_in_phase
            finished = next_cursor[0] >= len(evidence)
            if phase == "profile":
                job["partial"] = profile
                if finished:
                    self.service.profile.publish(
                        profile.strip(),
                        {
                            "version": version,
                            "evidence_commit": commit,
                            "generated_at": utc_timestamp(),
                            "fact_count": len(facts),
                            "unique_count": len({f["text"] for f in facts}),
                        },
                    )
                    job.update(
                        phase="hypotheses",
                        batch=0,
                        cursor=[0, 0],
                        phase_done=0,
                        phase_total=len(facts),
                        partial="",
                    )
                    if not facts:
                        job["items_done"] = total_items
                        job["state"] = "completed"
            else:
                if proposals:
                    for proposal in proposals:
                        try:
                            _, created = self.service.propose_inference_with_status(
                                proposal.text,
                                proposal.source_ids,
                                proposal.kind,
                                evidence_commit=commit,
                            )
                        except (sqlite3.Error, DatabaseError, OSError):
                            raise
                        except Exception as exc:  # noqa: BLE001 - 单条提案校验/业务失败不能中断整轮 Dream
                            record_event("reflection.proposal_skipped", exc)
                            continue
                        if created:
                            job["proposed"] += 1
                if finished:
                    job["state"] = "completed"
            if not job["remaining_requests"] and job["state"] == "queued":
                job["state"] = "paused"
            job.update(updated_at=utc_timestamp(), failures=0, retry_at=0)
            job.pop("error", None)
            job.pop("message", None)
            save_job(self.path, job)

    def failed(self, error: Exception, expected: str, generation: int) -> None:
        with self.service.work.write():
            job = read_job(self.path)
            if job and (job["id"], job["generation"], job["state"]) == (
                expected,
                generation,
                "queued",
            ):
                count = job.get("failures", 0) + 1
                job.update(
                    failures=count,
                    error=type(error).__name__,
                    message=failure_message(error, "Dream"),
                    updated_at=utc_timestamp(),
                    retry_at=time.time() + min(3600, 30 * 2 ** min(7, count - 1)),
                )
                if count >= 3:
                    job["state"] = "failed"
                if isinstance(error, DreamOutputTruncated):
                    job["retry_at"] = 0
                    job["state"] = "paused"
                save_job(self.path, job)
