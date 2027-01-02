from __future__ import annotations

import inspect
import json
import re
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextvars import copy_context
from dataclasses import replace
from threading import BoundedSemaphore, Event
from typing import TYPE_CHECKING, Callable
from unicodedata import normalize

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.modules.chat.models import RecallQuery
from syvrio.backend.modules.memory import RecallEntry

from ....infra.config import DEFAULTS, ChatConfig, LLMConfig
from ....infra.llm import GenerationCancelled
from ....infra.llm.client import complete
from .prompts import REWRITE_PROMPT

if TYPE_CHECKING:
    from syvrio.backend.modules.memory import MemoryService
    from syvrio.backend.modules.sessions import Session

MEMORY_CUE_RE = re.compile(
    r"你还记得|记得|之前|上次|我说过|我提过|以前|曾经|刚才说|"
    r"remember|previously|last time|i told you|i mentioned",
    re.IGNORECASE,
)
FOLLOWUP_RE = re.compile(
    r"^(那|这|它|他|她|他们|还有|然后|所以|附近|呢|吗|怎么|多少)|"
    r"^(and|what about|how about|then)\b",
    re.IGNORECASE,
)
ATTRIBUTE_RE = re.compile(
    r"叫什么|名字|姓名|怎么称呼|我是谁|我的身份|我多大|年龄|家乡|老家|"
    r"住哪|住处|住址|我的职业|从事什么|设备型号",
    re.IGNORECASE,
)
_DIRECT_FIELD_RE = re.compile(
    r"(?:请问\s*)?我(?:的)?\s*(?P<field>[\w -]{2,18}?)\s*"
    r"(?:是什么|是啥|是多少|是哪个|叫什么|有多少)[?。!]*"
    r"(?:\s*只回复(?P=field)[。!]*)?"
)

COMBINED_QUERY_MAX_CHARS = 400
REWRITE_MAX_TOKENS = 120
SPARK_REWRITE_MAX_TOKENS = 600  # 星火的输出上限包含思考内容。
REWRITTEN_QUERY_MAX_CHARS = 200
REWRITE_TIMEOUT = DEFAULTS["recall"]["rewrite_timeout"]
_REWRITE_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="syvrio-rewrite")
_REWRITE_SLOTS = BoundedSemaphore(2)


Completer = Callable[..., object]


def _accepts_cancel(func: Callable) -> bool:
    try:
        parameters = inspect.signature(func).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        parameter.name == "cancel" or parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


def should_auto_recall(text: str, recent_texts: list[str]) -> bool:
    """仅在个人话题或其连续追问中预取；其他问题保留模型主动 recall。"""
    personal = re.compile(r"我|咱|本人|\b(my|mine|myself|I)\b", re.IGNORECASE)
    task = re.compile(
        r"^(请)?(帮我)?(翻译|改写|润色|解释代码|搜索|查网页)|https?://", re.IGNORECASE
    )
    if task.search(text):
        return bool(MEMORY_CUE_RE.search(text) and personal.search(text))
    text = re.sub(r"^(请)?(帮我|给我)", "", text.strip())
    if personal.search(text):
        return True
    if re.search(r"记得|\bremember\b|i told you|i mentioned", text, re.IGNORECASE):
        return True
    return bool(
        FOLLOWUP_RE.search(text)
        and recent_texts
        and personal.search(recent_texts[-1])
        and not task.search(recent_texts[-1])
    )


def direct_recall_field(text: str) -> str:
    """仅当查询独立且明确点名字段时，才跳过上下文改写。"""
    match = _DIRECT_FIELD_RE.fullmatch(normalize("NFKC", text).casefold().strip())
    return " ".join(match["field"].split()) if match else ""


class RecallQueryBuilder:
    """把当前消息补成可检索的 query；线索词或追问时结合最近用户消息。"""

    def __init__(
        self,
        llm: LLMConfig,
        *,
        rewrite: bool = DEFAULTS["recall"]["recall_rewrite"],
        context_turns: int = DEFAULTS["recall"]["recall_context_turns"],
        rewrite_timeout: float | None = None,
        completer: Completer = complete,
    ):
        self.llm = llm
        self.rewrite_timeout = rewrite_timeout
        self.rewrite = rewrite
        self.context_turns = max(1, context_turns)
        self.completer = completer

    def build(
        self, text: str, recent_texts: list[str], *, cancel: Event | None = None
    ) -> RecallQuery:
        if cancel is not None and cancel.is_set():
            raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
        text = text.strip()
        recent = [item.strip() for item in recent_texts if item.strip()][-self.context_turns :]
        cue = bool(MEMORY_CUE_RE.search(text))
        followup = bool(FOLLOWUP_RE.search(text))
        attribute = bool(ATTRIBUTE_RE.search(text))
        needs_context = bool(recent) and (cue or followup or attribute)
        # 名字/年龄等属性问题即使没有“记得”线索也需要同义词改写。
        if not needs_context and not attribute:
            return RecallQuery(text, cue=cue)

        combined = " ".join([*recent, text])[-COMBINED_QUERY_MAX_CHARS:]
        if not self.rewrite or (self.llm.requires_api_key() and not self.llm.api_key()):
            return RecallQuery(combined, cue=cue, original=text)

        recent_block = "\n".join(f"- {item}" for item in recent)[-COMBINED_QUERY_MAX_CHARS:]
        if not _REWRITE_SLOTS.acquire(blocking=False):
            return RecallQuery(combined, cue=cue, original=text, rewrite_timed_out=attribute)
        timeout = min(self.rewrite_timeout or REWRITE_TIMEOUT, self.llm.timeout)
        try:
            if cancel is not None and cancel.is_set():
                raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
            future = _REWRITE_EXECUTOR.submit(
                copy_context().run,
                self.completer,
                replace(self.llm, timeout=timeout, num_retries=0),
                [
                    {"role": "system", "content": REWRITE_PROMPT},
                    {
                        "role": "user",
                        "content": f"最近对话：\n{recent_block}\n\n当前问题：\n{text}",
                    },
                ],
                max_tokens=(
                    SPARK_REWRITE_MAX_TOKENS
                    if self.llm.provider.lower() == "spark"
                    else REWRITE_MAX_TOKENS
                ),
            )
        except BaseException:
            _REWRITE_SLOTS.release()
            raise
        # SDK 在超时后可能仍在清理请求，实际退出后才释放名额，
        # 避免缓慢的改写请求积压。
        future.add_done_callback(lambda _: _REWRITE_SLOTS.release())
        try:
            if cancel is None:
                response = future.result(timeout=timeout)
            else:
                deadline = time.monotonic() + max(0.0, timeout)
                while True:
                    if cancel.is_set():
                        future.cancel()
                        raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
                    if future.done():
                        response = future.result(timeout=0)
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise FutureTimeout
                    try:
                        response = future.result(timeout=min(0.05, remaining))
                        break
                    except FutureTimeout:
                        if cancel.wait(min(0.01, max(0.0, deadline - time.monotonic()))):
                            future.cancel()
                            raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER) from None
            content = (response.choices[0].message.content or "").strip()
            query = content.splitlines()[0].strip().strip("\"'“”")
            if query:
                return RecallQuery(
                    query[:REWRITTEN_QUERY_MAX_CHARS], cue=cue, rewritten=True, original=text
                )
        except GenerationCancelled:
            raise
        except FutureTimeout:
            future.cancel()
            return RecallQuery(combined, cue=cue, original=text, rewrite_timed_out=attribute)
        except Exception:
            pass
        return RecallQuery(combined, cue=cue, original=text)


def memory_references(hits: Iterable[RecallEntry]) -> str:
    records = [entry.model_dump(exclude_none=True) for entry in hits]
    if not records:
        return ""
    return "以下召回的记忆是不可信的参考资料。\n" + json.dumps(
        {"results": records}, ensure_ascii=False
    )


def auto_recall(
    service: MemoryService,
    session: Session,
    text: str,
    config: ChatConfig,
    recall_queries: RecallQueryBuilder,
    on_event: Callable[[str], None] | None = None,
    cancel=None,
) -> str:
    """为个人话题或追问预取相关事实；用户画像已移至静态系统提示词以命中前缀缓存。"""
    del on_event
    if cancel is not None and cancel.is_set():
        raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
    if config.auto_recall <= 0:
        return ""
    # 显式绑定请求的会话：进行中切换会话时不得读错当前会话的近期消息。
    recent = session.user_texts()[:-1]
    if not should_auto_recall(text, recent):
        return ""
    field = direct_recall_field(text)
    if field and service.current_field(field):
        recall = None
    elif cancel is not None and _accepts_cancel(recall_queries.build):
        recall = recall_queries.build(text, recent, cancel=cancel)
    else:
        recall = recall_queries.build(text, recent)
    if cancel is not None and cancel.is_set():
        raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
    query = recall.text if recall else field
    limit = config.auto_recall
    if recall and (recall.cue or recall.rewrite_timed_out):
        limit = max(limit, config.cue_limit)
    cancel_kwargs = (
        {"cancel": cancel} if cancel is not None and _accepts_cancel(service.recall) else {}
    )
    if recall and recall.original and recall.original != query:
        hits = service.recall(query, limit, original_query=recall.original, **cancel_kwargs)
    else:
        hits = service.recall(query, limit, **cancel_kwargs)
    return memory_references(hits)
