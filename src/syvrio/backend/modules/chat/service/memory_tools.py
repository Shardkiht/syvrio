"""定义记忆工具的参数，由 MemoryService 校验并执行所有写入。"""

from __future__ import annotations

import json
from collections.abc import Callable

from pydantic import BaseModel, Field

from syvrio.backend.modules.chat.models import (
    Arguments,
    ChatSearch,
    Correction,
    Pending,
    SessionList,
    SessionRead,
    Source,
    Target,
    ToolOutcome,
    ToolSpec,
    Topic,
    Transition,
)
from syvrio.backend.modules.memory import (
    MemoryContext,
    MemoryCorrection,
    MemoryDraft,
    MemoryService,
    TimeRange,
    grounded_context,
    pending_view,
)
from syvrio.backend.modules.sessions import Session

from ....infra.config import DEFAULTS
from .evidence import RecallContext, emotion_sources
from .registry import ToolRegistry


class _Recall(Arguments):
    query: str = Field(min_length=1, description="保留自然问句和相关同义词，例如姓名、名字。")
    limit: int = Field(default=DEFAULTS["retrieval"]["default_limit"], ge=1)
    time_range: TimeRange | None = Field(
        default=None, description="闭区间日期过滤，start/end 至少填一"
    )
    location: str | None = Field(default=None, description="地点关键词")
    emotion: str | None = Field(default=None, description="情绪关键词（纯字符串，非对象）")


def _schema(model: type[BaseModel]) -> dict:
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def inline(node):
        if isinstance(node, list):
            return [inline(element) for element in node]
        if isinstance(node, dict):
            if "$ref" in node:
                return inline(definitions[node["$ref"].rsplit("/", 1)[-1]])
            return {key: inline(value) for key, value in node.items() if key != "title"}
        return node

    return inline(schema)


def register_memory_tools(
    tools: ToolRegistry,
    service: MemoryService,
    get_session: Callable[[], Session],
    evidence: RecallContext,
    timeout: float,
) -> None:
    def register(
        name: str, description: str, model: type[BaseModel], action: Callable, *, write=False
    ):
        def execute(arguments: dict) -> ToolOutcome:
            request = model.model_validate(arguments)
            payload = action(request)
            review = payload.get("status") == "review_required"
            display = f"{name}: review recalled evidence" if review else name
            if name == "recall":
                display = f'Recalled "{request.query}": {len(payload["results"])} hits'
            elif name == "read_topic":
                display = f'Read topic "{payload["topic"]}": {len(payload["entries"])} entries'
            elif name == "list_topics":
                display = f"Listed {len(payload['topics'])} topics"
            elif name == "list_sessions":
                display = f"Listed {len(payload['sessions'])} sessions"
            elif name == "search_chats":
                display = f'Searched chats "{request.query}": {len(payload["results"])} hits'
            elif name == "read_session":
                display = (
                    f'Read session "{payload["title"]}": '
                    f"{payload['returned_messages']}/{payload['total_messages']} messages"
                )
            return ToolOutcome(True, json.dumps(payload, ensure_ascii=False), display, data=payload)

        schema = _schema(model)
        if model is _Recall:
            schema["properties"]["limit"]["default"] = service.config.retrieval.default_limit
        tools.register(
            ToolSpec(name, description, schema, execute, timeout=timeout, mutating=write)
        )

    register(
        "recall",
        "检索与用户相关的已存事实；涉及用户个人信息或向用户询问个人情况前先调用，可按所需维度使用自然问句和同义词。time_range 匹配事件日期或事实成立的时段。",
        _Recall,
        lambda request: {
            "results": [
                entry.model_dump(exclude_none=True)
                for entry in service.recall(
                    **{
                        "limit": service.config.retrieval.default_limit,
                        **request.model_dump(exclude_none=True, exclude_unset=True),
                    }
                )
            ]
        },
    )
    register(
        "list_sessions",
        "列出未归档会话的目录（ID、标题、起止时间与消息数，不含正文），支持按日期范围和标题关键词筛选，用于定位要查阅的会话。",
        SessionList,
        lambda r: service.session_query.list_sessions(
            query=r.query,
            start_date=r.start_date,
            end_date=r.end_date,
            limit=r.limit,
            offset=r.offset,
            current_session_id=get_session().id,
        ),
    )
    register(
        "search_chats",
        "按关键词或连续原文片段搜索未归档会话的标题和对话正文，可按 start_date/end_date 筛日期或传 session_id 限定单条会话。"
        "返回原文片段、角色、时间、seq 和来源 ID；需要展开上下文时再用 read_session。",
        ChatSearch,
        lambda r: service.session_query.search_chats(
            r.query,
            r.limit,
            exclude_session="" if r.session_id else get_session().id,
            session_id=r.session_id,
            start_date=r.start_date,
            end_date=r.end_date,
            excerpt_before=80,
            excerpt_after=160,
            include_meta=True,
        ),
    )
    register(
        "read_session",
        "分段只读查看指定未归档会话的部分对话正文（受单次条数与字符预算硬限制，不会一次返回整条长会话）。"
        "可用 anchor_message_id 围绕命中消息展开，或用 before_seq/after_seq 按需翻页；默认读取最近一段。",
        SessionRead,
        lambda r: service.session_query.read_session(
            r.session_id,
            anchor_message_id=r.anchor_message_id,
            before_seq=r.before_seq,
            after_seq=r.after_seq,
            order=r.order,
            max_messages=r.max_messages,
            max_chars=r.max_chars,
        ),
    )
    register(
        "read_topic",
        "读取单个主题下的全部有效事实（含主题标题与收录说明）；只查主题目录不读条目请用 list_topics。",
        Topic,
        lambda r: service.read_topic(r.topic),
    )
    register(
        "list_topics",
        "列出所有已有记忆主题的目录（topic 标识、标题、收录说明与条目数，不含记忆正文），用于查目录或在写入前选择归属主题。",
        Arguments,
        lambda _: {"topics": service.topic_catalog()},
    )
    register(
        "read_memory_source",
        "按事实 ID 查阅一条原始用户消息，作为只读证据。",
        Source,
        lambda r: service.read_memory_source(r.memory_id, r.commit_id),
    )
    register(
        "review_pending",
        "查看所有等待人工确认的候选和问题。",
        Arguments,
        lambda _: {"pending": [pending_view(item) for item in service.pending()]},
    )

    def mutate(name: str, request: BaseModel) -> dict:
        payload = (
            request.model_dump(exclude_unset=True)
            if name == "correct"
            else request.model_dump(exclude_none=True)
        )
        target = payload.get("memory_id")
        session = get_session()
        message_id = session.last_user_message_id()
        if not message_id:
            raise ValueError("A chat write requires an original user message.")
        source = {"session_id": session.id, "message_id": message_id}
        draft = None
        if name == "correct":
            patch = {k: v for k, v in payload.items() if k != "memory_id"}
            updates = patch.get("context") or {}
            if isinstance(updates.get("emotion"), dict):
                sources = emotion_sources(session, message_id)
                quoted = {
                    k: v
                    for k, v in updates["emotion"].items()
                    if v is None or any(v in source for source in sources)
                }
                if quoted:
                    updates["emotion"] = quoted
                else:
                    updates.pop("emotion")
            draft = MemoryCorrection.model_validate(patch)
        elif "text" in payload:
            draft = MemoryDraft.model_validate(
                {key: value for key, value in payload.items() if key in MemoryDraft.model_fields}
            )
            service.validate_draft(draft)
            if draft.context and draft.context.emotion:
                grounded = grounded_context(draft.context, *emotion_sources(session, message_id))
                draft = draft.model_copy(update={"context": grounded})
                if grounded is None:
                    payload.pop("context", None)
                else:
                    payload["context"] = grounded.model_dump(exclude_none=True)

        def query() -> str:
            if isinstance(draft, MemoryCorrection):
                return service.preview_correction(target, draft).recall_query
            if target:
                entry = service.require_entry(target, include_deprecated=name == "deprecate")
                return f"{entry.text} {draft.text}" if draft and draft.text else entry.text
            return draft.text

        boundary = payload.get("previous_valid_to")
        if boundary is not None:
            MemoryContext(valid_to=boundary)

        new_fact = name in {"memorize", "create_pending"}

        def write() -> dict:
            if name == "create_pending":
                item = service.create_pending(
                    draft, payload["question"], payload.get("related_ids", []), **source
                )
                return {"pending": pending_view(item)}
            previous: dict | None = None
            if name == "deprecate":
                previous = (
                    service.require_entry(target, include_deprecated=True)
                    .as_recall()
                    .model_dump(exclude_none=True)
                )
                entry = service.deprecate(target, **source)
            elif name == "transition":
                previous = service.require_entry(target).as_recall().model_dump(exclude_none=True)
                entry = service.transition(target, draft, previous_valid_to=boundary, **source)
            elif name == "correct":
                previous = service.require_entry(target).as_recall().model_dump(exclude_none=True)
                entry = service.correct(target, draft, session_scoped=True, **source)
            else:
                entry = service.memorize(draft, **source)
            result = {"memory": entry.as_recall().model_dump(exclude_none=True)}
            if previous is not None:
                result["previous"] = previous
            return result

        return evidence.run(
            name,
            payload,
            query,
            write,
            target_id=target,
            include_pending=new_fact,
            related_ids=tuple(payload.get("related_ids", [])),
        )

    mutations = [
        (
            "memorize",
            MemoryDraft,
            "新增用户明确陈述且值得长期保留的新事实（含提问或闲聊中作为既定前提透露的个人情况，如身体反应、习惯、偏好、经历与计划）。"
            "仅用于库中尚无对应记录的新信息；若核验发现已有同事件条目，请改用 correct 补全而非拆分新条。首次调用返回相关记忆供核验，再次调用落盘。",
        ),
        (
            "correct",
            Correction,
            "修改或补充已有事实的内容、上下文或归属主题（含更正错误、补全同一事件的后续细节或调整单条记忆的 topic），仅传要更新的字段。"
            "跨会话修改时首次调用返回相关记忆供核验，再次调用落盘。",
        ),
        (
            "transition",
            Transition,
            "记录事实随时间发生的真实状态变化，保留旧事实作为历史。仅在明确知道旧结束时间或新开始时间时填写 previous_valid_to 或 context.valid_from。"
            "首次调用返回相关记忆供核验，再次调用落盘。",
        ),
        (
            "deprecate",
            Target,
            "软弃用不再适用的目标记忆，保留其原文和来源。首次调用返回相关记忆供核验，再次调用落盘。",
        ),
        (
            "create_pending",
            Pending,
            "关键歧义暂未厘清且值得留待用户稍后审核时创建待审候选。question 写明待确认问题，related_ids 仅引用已有事实 ID。"
            "首次调用返回相关记忆与已有主题供核验，再次调用落盘。",
        ),
    ]
    for name, model, description in mutations:
        register(name, description, model, lambda req, op=name: mutate(op, req), write=True)
