"""只读固定证据版本，为发生变化的正式事实生成待人工审核的配对建议。"""

import logging
import time
from bisect import bisect_left
from collections import Counter, defaultdict
from math import log1p

from pydantic import ValidationError

from syvrio.backend.modules.memory.models import MAX_CANDIDATES, Assessment, Shortlist

from ....infra.observability.diagnostics import record_event
from ....infra.persistence.database import transaction
from ..prompts import MAINTENANCE_PROMPT as PROMPT
from ..repo import audit
from ..repo.jobs import (
    defer_maintenance,
    finish_maintenance_recheck,
    job_key,
    next_maintenance_recheck,
    read_job,
    save_job,
)
from ..retrieval import KeywordRetriever, tokenize
from ..service.temporal import date_bounds
from . import model

INTERVAL = 7 * 24 * 3600
MAX_QUERY_TERMS = 8
POSTING_RADIUS = 16
MAX_SHORTLIST = 128
MAX_MAINTENANCE_FAILURES = 6


def _exhausted(job) -> bool:
    return (
        job.get("state") == "failed"
        and int(job.get("failures", 0) or 0) >= MAX_MAINTENANCE_FAILURES
    )


def _different_scope(a, b):
    if not a or not b:
        return False
    if a.location and b.location and a.location.strip().casefold() != b.location.strip().casefold():
        return True
    for left, right in ((a, b), (b, a)):
        # 事件日期不界定状态有效期；只有明确分离的有效期才排除，其他交给模型判断。
        end = left.valid_to
        start = right.valid_from
        if end and start and date_bounds(end)[1] < date_bounds(start)[0]:
            return True
    return False


class CandidateIndex:
    """固定切点建一次倒排表。每个查询只交给既有 BM25 有界的候选集。"""

    def __init__(self, store, commit, *, max_shortlist: int = MAX_SHORTLIST):
        self.commit = commit
        self.max_shortlist = max_shortlist
        self.retriever = KeywordRetriever(store)
        self.entries = {e.id: e for e in store.active_entries_at(commit)}
        self.checked = set()
        terms = {key: set(tokenize(e.index_text)) for key, e in self.entries.items()}
        counts = Counter(token for words in terms.values() for token in words)
        self.weights = {
            token: log1p((len(terms) - n + 0.5) / (n + 0.5)) for token, n in counts.items()
        }
        self.signatures = {
            key: tuple(sorted(words, key=lambda t: (counts[t], t))) for key, words in terms.items()
        }
        # 倒排表按内容签名排列，词序不同的相同词集相邻。每个词只探测有界窗口。
        self.postings = defaultdict(list)
        for key in sorted(self.entries, key=lambda k: (self.signatures[k], k)):
            for token in self.signatures[key]:
                self.postings[token].append(key)

    def candidates(self, target):
        tokens = self.signatures[target.id]
        ids = set()
        for token in tokens[:MAX_QUERY_TERMS]:
            posting = self.postings[token]
            pos = bisect_left(posting, tokens, key=self.signatures.__getitem__)
            ids.update(posting[max(0, pos - POSTING_RADIUS) : pos + POSTING_RADIUS])
        records = [self.entries[key] for key in sorted(ids) if key != target.id]
        eligible = [
            e
            for e in records
            if e.id != target.supersedes
            and e.supersedes != target.id
            and not _different_scope(e.context, target.context)
        ]
        query = set(tokens)
        eligible.sort(
            key=lambda e: -sum(self.weights[t] for t in self.signatures[e.id] if t in query)
        )
        hits = self.retriever.search(
            target.index_text,
            limit=MAX_CANDIDATES,
            snapshot=Shortlist(eligible[: self.max_shortlist]),
        )
        return {h.id: self.entries[h.id] for h in hits}


class Maintenance:
    def __init__(self, service):
        self.service = service
        self.key = job_key(service.paths, "maintenance", "scan")
        self.reviews = service.maintenance_reviews
        self.index = None

    def _interval(self) -> float:
        return max(60.0, self.service.config.maintenance.interval_hours * 3600)

    def status(self):
        return read_job(self.key) or {"state": "idle", "cursor": 0}

    def schedule_first_run(self):
        if read_job(self.key) is None:
            with self.service.work.write():
                if read_job(self.key) is None:
                    save_job(
                        self.key,
                        {"state": "idle", "cursor": 0, "next_at": time.time() + self._interval()},
                    )

    def _queue(self, db, cursor, now=None):
        job = {
            "state": "queued",
            "cursor": cursor,
            "start_cursor": cursor,
            "through": audit.latest_sequence(db),
            "evidence_commit": self.service.store.evidence_commit(),
            "started_at": time.time() if now is None else now,
            "checked": 0,
            "suggestions_found": 0,
        }
        save_job(self.key, job)
        return job

    def _resume(self, job, *, reset_failures: bool = False):
        resumed = {k: v for k, v in job.items() if k not in {"error", "message", "next_at"}}
        if reset_failures:
            resumed.pop("failures", None)
        resumed["state"] = "queued"
        save_job(self.key, resumed)
        return resumed

    def request(self):
        with transaction(self.service.paths) as db:
            job = self.status()
            if job["state"] == "queued":
                return job
            if job["state"] == "failed":
                return self._resume(job, reset_failures=True)
            return self._queue(db, job["cursor"])

    def reschedule(self, now: float | None = None, *, next_at: float | None = None) -> None:
        """修改自动维护开关、周期或下次开始时间后，立即更新非运行中任务的下一次扫描时间。"""
        now = time.time() if now is None else now
        target = float(next_at) if next_at is not None else now + self._interval()
        allowed_states = (
            {"idle", "completed", "failed"} if next_at is not None else {"idle", "completed"}
        )
        with transaction(self.service.paths):
            job = self.status()
            if job["state"] == "failed" and (next_at is not None or _exhausted(job)):
                # 手动重排时间或已达上限后的配置/模型变更，清除失败状态并恢复自动调度。
                save_job(
                    self.key,
                    {"state": "idle", "cursor": job.get("cursor", 0), "next_at": target},
                )
            elif job["state"] in allowed_states:
                save_job(self.key, {**job, "next_at": target})

    def due(self, now):
        job = self.status()
        if job["state"] == "queued":
            return True
        if _exhausted(job):
            return False
        if not self.service.config.maintenance.enabled:
            return False
        return job.get("next_at", 0) <= now

    def tick(self, stop):
        now = time.time()
        job = self.status()
        interval = self._interval()
        if job["state"] != "queued":
            if _exhausted(job):
                return False
            with transaction(self.service.paths) as db:
                if self.status() != job or job.get("next_at", 0) > now:
                    return False
                if job["state"] == "failed" and (
                    not job.get("started_at") or now - job["started_at"] < interval
                ):
                    self._resume(job)
                else:
                    # 新周期已到且上一轮仍未完成时，忽略旧快照，按最新证据重排。
                    self._queue(db, job["cursor"], now)
            return True
        if job.get("started_at") and now - job["started_at"] >= interval:
            with transaction(self.service.paths) as db:
                if self.status() == job:
                    self._queue(db, job["cursor"], now)
            return True
        if stop.is_set():
            return False
        try:
            return self._step(job, stop)
        except Exception as exc:
            record_event("maintenance.failed", exc)
            with transaction(self.service.paths):
                if self.status() == job:
                    # 重试沿用同一已提交切点和游标，与进程重启后的续跑一致。
                    failures = int(job.get("failures", 0) or 0) + 1
                    exhausted = failures >= MAX_MAINTENANCE_FAILURES
                    save_job(
                        self.key,
                        {
                            **job,
                            "state": "failed",
                            "next_at": 0
                            if exhausted
                            else now + min(3600, 30 * 2 ** min(failures - 1, 7)),
                            "failures": failures,
                            "error": type(exc).__name__,
                            "message": model.failure_message(exc, "Maintenance"),
                        },
                    )
                    if exhausted:
                        logging.getLogger(__name__).warning(
                            "Maintenance job stopped after %d failures", failures
                        )
            self.index = None
            return False

    def _step(self, job, stop):
        cut = job["evidence_commit"]
        with transaction(self.service.paths, write=False) as db:
            retry = next_maintenance_recheck(db, cut)
            change = (
                (job["cursor"], retry)
                if retry
                else audit.next_memory_change(db, job["cursor"], job["through"])
            )
        if not change:
            with transaction(self.service.paths) as db:
                if self.status() == job and not stop.is_set():
                    if next_maintenance_recheck(db, self.service.store.evidence_commit()):
                        self._queue(db, job["through"])
                    else:
                        now = time.time()
                        save_job(
                            self.key,
                            {
                                "state": "completed",
                                "cursor": job["through"],
                                "through": job["through"],
                                "started_at": job.get("started_at"),
                                "completed_at": now,
                                "checked": job.get("checked", 0),
                                "suggestions_found": job.get("suggestions_found", 0),
                                "next_at": now + self._interval(),
                            },
                        )
            self.index = None
            return True
        seq, key = change
        target = None
        candidates = {}
        suggestions = []
        if self.index is None or self.index.commit != job["evidence_commit"]:
            self.index = CandidateIndex(
                self.service.store,
                job["evidence_commit"],
                max_shortlist=self.service.config.maintenance.max_shortlist,
            )
        # 同一事实在切点之前可以经历多次变更。审计逐条推进，固定版本只比较一次。
        target = self.index.entries.get(key) if key not in self.index.checked else None
        candidates = self.index.candidates(target) if target else {}
        candidates = {k: e for k, e in candidates.items() if not self.reviews.known(target, e)}
        if candidates and not stop.is_set():

            def evidence(e):
                return {
                    "id": e.id,
                    "topic": e.topic,
                    "text": e.text,
                    "recorded_at": e.timestamp,
                    "context": e.context.model_dump(exclude_none=True) if e.context else {},
                }

            try:
                with model.verification_scope(self.service.paths):
                    result = model.ask(
                        self.service.config,
                        PROMPT,
                        {
                            "target": evidence(target),
                            "candidates": [evidence(e) for e in candidates.values()],
                        },
                        Assessment,
                    )
            except ValidationError as exc:
                record_event("maintenance.entry_skipped", exc)
                target = None
                candidates = {}
                suggestions = []
            else:
                try:
                    suggestions = result.suggestions
                    ids = [s.candidate_id for s in suggestions]
                    if len(set(ids)) != len(ids) or set(ids) - candidates.keys():
                        raise ValueError("Maintenance returned an unknown or repeated candidate.")
                except ValueError as exc:
                    record_event("maintenance.entry_skipped", exc)
                    target = None
                    candidates = {}
                    suggestions = []
        with transaction(self.service.paths) as db:
            if stop.is_set() or self.status() != job:
                return False
            for expected in [target, *candidates.values()] if target else []:
                actual = self.service.store.find(expected.id)
                if not actual or actual.status != "active" or actual.revision != expected.revision:
                    # 本轮继续使用固定视图；下一轮即使该事实本身没变也重新检索。
                    defer_maintenance(db, key, cut)
                    break
            else:
                for s in suggestions:
                    self.reviews.suggest(target, candidates[s.candidate_id], s.kind, s.reason)
                if retry:
                    finish_maintenance_recheck(db, key, cut)
            save_job(
                self.key,
                {
                    **job,
                    "cursor": seq,
                    "failures": 0,
                    "checked": job.get("checked", 0) + (1 if target else 0),
                    "suggestions_found": job.get("suggestions_found", 0) + len(suggestions),
                },
            )
        if self.index is not None:
            self.index.checked.add(key)
        return True
