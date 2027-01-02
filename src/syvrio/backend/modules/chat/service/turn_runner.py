"""单回合对话执行器：工具并行调度、安全插入、模型重试与回复落盘。"""

from __future__ import annotations

import inspect
import time
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import asdict, replace
from itertools import groupby, islice
from threading import Event
from typing import TYPE_CHECKING

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.llm import ChatModelError, GenerationCancelled, LiteLLMChatModel
from syvrio.backend.infra.llm.models import AssistantTurn, ToolCall, Usage
from syvrio.backend.infra.llm.protocols import ChatModel
from syvrio.backend.infra.persistence import new_attempt_id, new_message_id
from syvrio.backend.modules.chat.models import (
    AgentReply,
    CompactionPhase,
    ContextPlan,
    ExtraTurnInput,
    InsertionRequest,
    MessageAttachment,
    ThinkingUpdate,
    ToolOutcome,
)
from syvrio.backend.modules.memory import TurnJournal, TurnUndoError
from syvrio.backend.modules.sessions import Session, SessionGateway

from ....infra.llm.stream import chat_history, classify_llm_error
from ....infra.observability.diagnostics import record_event
from ....infra.observability.latency import TurnLatency, elapsed_ms
from ....infra.persistence.attachments import AttachmentBatch
from ....infra.persistence.llm_usage import record_llm_usage
from ....infra.security.secrets import redact_secrets
from .context import estimate_tool_tokens, format_user_content, record_to_message
from .evidence import RecallContext
from .file_tools import document_paths
from .insertion import TurnInsertion
from .recall import auto_recall
from .tools import (
    PARALLEL_NETWORK_LIMIT,
    PARALLEL_TOOLS,
    ToolRegistry,
    build_tools,
    cancelled_tool,
)
from .turn_undo import prepare_retry_turn

if TYPE_CHECKING:
    from .runtime import AgentRuntime, TurnSettings


def _accepts_cancel(func: Callable) -> bool:
    try:
        parameters = inspect.signature(func).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        parameter.name == "cancel" or parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


def _execute_tool(tools: ToolRegistry, call: ToolCall, cancel: Event | None) -> ToolOutcome:
    if _accepts_cancel(tools.execute):
        return tools.execute(call.name, call.arguments, cancel=cancel)
    return tools.execute(call.name, call.arguments)


def _tool_results(
    tools: ToolRegistry,
    calls: list[ToolCall],
    on_progress: Callable[[str], None] | None,
    cancel: Event | None,
) -> Iterator[tuple[ToolCall, ToolOutcome]]:
    def ready(call: ToolCall) -> bool:
        if on_progress is not None and not (cancel and cancel.is_set()):
            on_progress(f"Calling tool: {call.name}")
        return not (cancel and cancel.is_set())

    def kind(call: ToolCall) -> str:
        if call.name in PARALLEL_TOOLS:
            return "network"
        return "serial"

    for batch_kind, group in groupby(calls, key=kind):
        if batch_kind == "serial":
            for call in group:
                yield (
                    call,
                    _execute_tool(tools, call, cancel) if ready(call) else cancelled_tool(),
                )
            continue
        # 遇到非网络工具调用时，先完成之前的调用，并按模型给出的次序关联结果。
        while batch := list(islice(group, PARALLEL_NETWORK_LIMIT)):
            waits = [
                tools.start(call.name, call.arguments, cancel=cancel, shared_deadline=True)
                if ready(call)
                else cancelled_tool
                for call in batch
            ]
            for call, wait in zip(batch, waits, strict=True):
                yield call, wait()


def _journaled_tool_results(journal, tools, calls, on_progress, cancel):
    with journal.capture():
        yield from _tool_results(tools, calls, on_progress, cancel)


def _message_from_record(record: dict) -> dict:
    return record_to_message(record) or {"role": "assistant", "content": ""}


def append_assistant(
    sessions: SessionGateway,
    session: Session,
    turn: AssistantTurn,
    on_thinking: Callable[[ThinkingUpdate], None] | None = None,
    *,
    interrupted: bool = False,
    turn_root: str | None = None,
    attempt_id: str | None = None,
) -> dict:
    record = {
        "type": "assistant",
        "id": new_message_id(),
        "content": turn.content,
        "tool_calls": [
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in turn.tool_calls
        ],
    }
    if turn_root:
        record["turn_root"] = turn_root
    if attempt_id:
        record["attempt_id"] = attempt_id
    if interrupted:
        record["interrupted"] = True
    if turn.reasoning_content or turn.reasoning_fragments:
        record["reasoning"] = {
            "text": turn.reasoning_content,
            "fragments": turn.reasoning_fragments,
            "source": turn.reasoning_source,
            "seconds": turn.reasoning_seconds,
        }
    saved = sessions.append(session, record)
    if on_thinking is not None and turn.reasoning_content:
        reasoning = saved["reasoning"]
        on_thinking(ThinkingUpdate(reasoning["text"], saved["id"], reasoning["seconds"]))
    return saved


def chat_with_retry(
    model: ChatModel,
    messages: list[dict],
    tools: list[dict],
    on_delta: Callable[[str], None] | None = None,
    cancel: Event | None = None,
    on_thinking: Callable[[ThinkingUpdate], None] | None = None,
) -> AssistantTurn:
    native_adapter = isinstance(model, LiteLLMChatModel)
    if not native_adapter:
        messages, _ = chat_history(None, messages)
    if on_delta is not None or on_thinking is not None:
        # 流式不做循环级重试：中断重发会让界面收到重复 delta。
        parts: list[str] = []
        thoughts: list[str] = []

        def delta(text: str) -> None:
            if cancel is not None and cancel.is_set():
                raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
            parts.append(text)
            if on_delta is not None:
                on_delta(text)

        def reasoning(text: str) -> None:
            if cancel is not None and cancel.is_set():
                raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
            thoughts.append(text)
            if on_thinking is not None:
                on_thinking(ThinkingUpdate(text))

        try:
            kwargs = {"cancel": cancel, "on_reasoning": reasoning} if native_adapter else {}
            turn = model.chat(messages, tools, on_delta=delta, **kwargs)
            if cancel is not None and cancel.is_set():
                raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
            return turn
        except ChatModelError as exc:
            exc.partial_content = "".join(parts)
            exc.partial_reasoning = "".join(thoughts)
            raise
        except Exception as exc:
            code, message = classify_llm_error(exc)
            record_event("chat.llm_failed", exc)
            error = ChatModelError(message, code=code)
            error.partial_content = "".join(parts)
            error.partial_reasoning = "".join(thoughts)
            raise error from exc
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            return model.chat(messages, tools)
        except ChatModelError:
            raise
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
    if last_error is not None:
        record_event("chat.llm_failed", last_error)
    code, message = classify_llm_error(last_error) if last_error is not None else ("llm_failed", "")
    if not message:
        from ....infra.llm.stream import llm_error_message

        message = llm_error_message(code)
    raise ChatModelError(message, code=code)


def run_turn(
    runtime: AgentRuntime,
    session: Session,
    text: str,
    on_event: Callable[[str], None] | None,
    on_delta: Callable[[str], None] | None,
    on_progress: Callable[[str], None] | None,
    cancel: Event | None,
    latency: TurnLatency,
    on_user_message: Callable[[str], None] | None = None,
    on_thinking: Callable[[ThinkingUpdate], None] | None = None,
    on_tool: Callable[[bool, str | None], None] | None = None,
    on_compaction: Callable[[CompactionPhase], None] | None = None,
    insertion: TurnInsertion | None = None,
    on_inserted: Callable[[str, str], None] | None = None,
    attachments: AttachmentBatch | None = None,
    *,
    settings: TurnSettings,
    replace_message_id: str | None = None,
    retry_turn_root: str | None = None,
    attempt_id: str | None = None,
    turn_meta: dict[str, str | None] | None = None,
    delivery: tuple[str, int] | None = None,
    extra_inputs: list[ExtraTurnInput] | None = None,
) -> AgentReply:
    model, context, recall_queries = settings.model, settings.context, settings.recall_queries
    config = context.config
    attempt_id = attempt_id or new_attempt_id()
    if turn_meta is not None:
        turn_meta["attempt_id"] = attempt_id

    def progress(phase: str) -> None:
        if cancel is not None and cancel.is_set():
            raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
        if on_progress is not None:
            on_progress(phase)
        if cancel is not None and cancel.is_set():
            raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)

    additional_inputs: list[dict] = []
    additional_plain: dict[int, str] = {}
    extra_paths: list = []
    has_extra_attachments = False

    if retry_turn_root is not None:
        retry_inputs = runtime.sessions.latest_turn_inputs(session.id)
        if not retry_inputs or not any(
            str(item.get("id")) == retry_turn_root for item in retry_inputs
        ):
            raise TurnUndoError(ErrorMessage.ONLY_THE_LATEST_TURN_CAN_BE_UNDONE)
        restored_attachments: dict[str, AttachmentBatch | None] = {}
        for item in retry_inputs:
            files = item.get("attachments") or []
            restored_attachments[str(item["id"])] = (
                AttachmentBatch.restore(runtime.service.paths.attachments_dir, files)
                if files
                else None
            )
        inputs = prepare_retry_turn(
            runtime.service,
            runtime.sessions,
            session,
            retry_turn_root,
            attempt_id,
            validated_inputs=retry_inputs,
        )
        message_id = str(inputs[0]["id"])
        text = str(inputs[0].get("content") or "")
        attachments = restored_attachments.get(message_id)
        journal = TurnJournal(runtime.service.paths, session.id, message_id)
        if turn_meta is not None:
            turn_meta["turn_root"] = message_id
        if on_user_message is not None:
            on_user_message(message_id)
        recall_parts = [text] if text else []
        for extra in inputs[1:]:
            extra_text = str(extra.get("content") or "")
            extra_att = restored_attachments.get(str(extra["id"]))
            if extra_att:
                has_extra_attachments = True
            extra_at = extra.get("at") or next(
                (
                    item.get("at")
                    for item in reversed(session.records)
                    if item.get("id") == extra["id"] and item.get("at")
                ),
                None,
            )
            extra_plain = format_user_content(extra_text, extra_at)
            extra_content = format_user_content(
                extra_att.model_content(extra_text) if extra_att else extra_text, extra_at
            )
            additional_inputs.append({"role": "user", "content": extra_content})
            if isinstance(extra_content, list):
                additional_plain[id(extra_content)] = extra_plain
            if extra_text:
                recall_parts.append(extra_text)
            if extra_att:
                extra_paths.extend(extra_att.documents())
            elif runtime.allow_local_paths and extra_text:
                extra_paths.extend(document_paths(extra_text))
    else:
        message_id = new_message_id()
        if turn_meta is not None:
            turn_meta["turn_root"] = message_id
        journal = TurnJournal(runtime.service.paths, session.id, message_id)
        record = {
            "type": "message",
            "id": message_id,
            "turn_root": message_id,
            "role": "user",
            "content": text,
        }
        if attachments:
            record["attachments"] = [asdict(item) for item in attachments.files]
        with attachments.sending(runtime.service.paths) if attachments else nullcontext():
            with runtime.service.work.write():
                if replace_message_id is not None:
                    runtime.undo(session, expected_latest=replace_message_id, replacement=record)
                elif delivery is not None:
                    runtime.sessions.append_delivery(session, record, *delivery)
                else:
                    runtime.sessions.append(session, record)
        if on_user_message is not None:
            # 立即上报本条用户消息 ID；生成期间 /undo 用它精确撤销当前回合。
            on_user_message(message_id)
        recall_parts = [text] if text else []
        if extra_inputs:
            for extra in extra_inputs:
                extra_text = redact_secrets(extra.text.strip())
                extra_att: AttachmentBatch | None = extra.attachments
                if not extra_text and not (extra_att and extra_att.files):
                    continue
                extra_id = new_message_id()
                extra_record: dict = {
                    "type": "message",
                    "id": extra_id,
                    "turn_root": message_id,
                    "role": "user",
                    "content": extra_text,
                }
                if extra_att:
                    has_extra_attachments = True
                    extra_record["attachments"] = [asdict(item) for item in extra_att.files]
                with extra_att.sending(runtime.service.paths) if extra_att else nullcontext():
                    with runtime.service.work.write():
                        if extra.delivery is not None:
                            runtime.sessions.append_delivery(session, extra_record, *extra.delivery)
                        else:
                            runtime.sessions.append(session, extra_record)
                if extra.on_saved is not None:
                    extra.on_saved(extra_id)
                if on_inserted is not None:
                    insert_kwargs: dict[str, object] = {}
                    if extra_att and extra_att.files:
                        insert_kwargs["attachments"] = [
                            MessageAttachment.model_validate(item, from_attributes=True)
                            for item in extra_att.files
                        ]
                    if extra.delivery is not None:
                        insert_kwargs["submission_id"] = extra.delivery[0]
                    if insert_kwargs:
                        try:
                            on_inserted(extra_id, extra_text, **insert_kwargs)  # type: ignore[call-arg]
                        except TypeError:
                            if "attachments" in insert_kwargs:
                                try:
                                    on_inserted(
                                        extra_id,
                                        extra_text,
                                        attachments=insert_kwargs["attachments"],  # type: ignore[call-arg]
                                    )
                                except TypeError:
                                    on_inserted(extra_id, extra_text)
                            else:
                                on_inserted(extra_id, extra_text)
                    else:
                        on_inserted(extra_id, extra_text)
                extra_at = next(
                    (
                        item.get("at")
                        for item in reversed(session.records)
                        if item.get("id") == extra_id and item.get("at")
                    ),
                    None,
                )
                extra_plain = format_user_content(extra_text, extra_at)
                extra_content = format_user_content(
                    extra_att.model_content(extra_text) if extra_att else extra_text, extra_at
                )
                additional_inputs.append({"role": "user", "content": extra_content})
                if isinstance(extra_content, list):
                    additional_plain[id(extra_content)] = extra_plain
                if extra_text:
                    recall_parts.append(extra_text)
                if extra_att:
                    extra_paths.extend(extra_att.documents())
                elif runtime.allow_local_paths and extra_text:
                    extra_paths.extend(document_paths(extra_text))

    progress("Preparing context")
    recall_events: list[str] = []
    started = time.monotonic()
    latency.event("recall.started")
    recall_query_text = "\n\n".join(recall_parts) if recall_parts else text
    if cancel is not None and cancel.is_set():
        raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
    memory_context = auto_recall(
        runtime.service,
        session,
        recall_query_text,
        config,
        recall_queries,
        recall_events.append,
        cancel=cancel,
    )
    latency.event("recall.finished", elapsed_ms=elapsed_ms(started))
    if cancel is not None and cancel.is_set():
        raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)
    started = time.monotonic()
    latency.event("context.started")
    paths = (
        attachments.documents()
        if attachments
        else document_paths(text)
        if runtime.allow_local_paths
        else []
    )
    if extra_paths:
        paths = list(dict.fromkeys([*paths, *extra_paths]))
    evidence = RecallContext(runtime.service, session_id=session.id)
    session_entries = runtime.service.session_entries(session.id)
    if session_entries:
        evidence.seed_session_memories(session.id, session_entries)
        session_lines = [
            f"- [{entry.id} rev={entry.revision} topic={entry.topic}] {entry.text}"
            for entry in session_entries
        ]
        session_block = (
            "本会话已记录的记忆（如需补充细节或修正请直接调用 correct）：\n"
            + "\n".join(session_lines)
        )
        memory_context = f"{memory_context}\n\n{session_block}" if memory_context else session_block
    # 回合开始时固定路由快照：保存路由只影响之后的回合，进行中的回合（含插入
    # 消息后重建的工具）沿用同一份搜索与抓取配置。
    app_config = replace(runtime.app_config)
    tools = build_tools(
        runtime.service,
        session,
        config=app_config,
        timeout=config.tool_timeout,
        file_paths=paths,
        evidence=evidence,
        llm_config=settings.llm_config,
    )
    schema_tokens = estimate_tool_tokens(tools.schemas())
    if not paths:
        runtime._meter_tools = runtime._tool_settings(), schema_tokens
    from .runtime import _PROFILE_ERROR_SINK

    profile_token = _PROFILE_ERROR_SINK.set(recall_events.append)
    try:
        system_prompt = runtime._system_prompt()
    finally:
        _PROFILE_ERROR_SINK.reset(profile_token)
    current_at = next(
        (
            item.get("at")
            for item in reversed(session.records)
            if item.get("id") == message_id and item.get("at")
        ),
        None,
    )
    user_text = format_user_content(text, current_at)
    current_input = format_user_content(
        attachments.model_content(text) if attachments else text, current_at
    )

    def _strip_cached_images(content: str | list[dict]) -> str:
        if isinstance(content, str):
            return content
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                return str(part.get("text", ""))
        return ""

    def prepare_context(tool_tokens: int, active_plan: ContextPlan | None = None) -> ContextPlan:
        prepared = context.prepare(
            session,
            system_prompt,
            current_input,
            current_id=message_id,
            current_at="",
            memory_context=memory_context,
            on_compaction=on_compaction,
            tool_tokens=tool_tokens,
            active_plan=active_plan,
            additional_inputs=additional_inputs,
            cancel=cancel,
        )
        if prepared is not active_plan or attachments or has_extra_attachments:
            runtime.last_plan = prepared
            if any(isinstance(msg.get("content"), list) for msg in prepared.messages):
                # 保留用户原文，避免缓存当前或历史图片字节。
                cached = [
                    {
                        **msg,
                        "content": user_text
                        if msg["content"] is current_input
                        else additional_plain.get(
                            id(msg["content"]), _strip_cached_images(msg["content"])
                        ),
                    }
                    if isinstance(msg.get("content"), list)
                    else msg
                    for msg in prepared.messages
                ]
                runtime.last_plan = replace(prepared, messages=cached)
            runtime.last_plan_session = session.id
        return prepared

    plan = prepare_context(schema_tokens)
    latency.event(
        "context.finished",
        elapsed_ms=elapsed_ms(started),
        estimated_tokens=plan.estimated_tokens,
        compacted=plan.compacted,
    )
    events: list[str] = []

    def emit(event: str) -> None:
        # 事件实时通知界面，同时保留在 reply.events 里供测试与调用方复用。
        events.append(event)
        if on_event is not None:
            on_event(event)

    for event in recall_events + plan.events:
        emit(event)
    usage = Usage()
    steps = 0
    final = ""
    completed = False
    needs_wrap_up = True

    def request_model(schemas: list[dict]) -> AssistantTurn:
        nonlocal plan
        if steps:
            prepared = prepare_context(estimate_tool_tokens(schemas), plan)
            if prepared is not plan:
                plan = prepared
                evidence.invalidate()
                for event in plan.events:
                    emit(event)
        evidence.begin_model_request()
        with latency.model_step() as started:
            try:
                turn = chat_with_retry(
                    model,
                    plan.messages,
                    schemas,
                    on_delta=on_delta,
                    cancel=cancel,
                    on_thinking=on_thinking,
                )
            except GenerationCancelled:
                raise
            except ChatModelError as exc:
                reasoning = getattr(exc, "partial_reasoning", "")
                partial = getattr(exc, "partial_content", "")
                if reasoning or partial:
                    append_assistant(
                        runtime.sessions,
                        session,
                        AssistantTurn(
                            content=partial,
                            reasoning_content=reasoning,
                        ),
                        on_thinking,
                        interrupted=True,
                        turn_root=message_id,
                        attempt_id=attempt_id,
                    )
                raise
            record_llm_usage(
                runtime.service.paths,
                provider=settings.llm_config.provider,
                model=settings.llm_config.model,
                source="chat",
                prompt_tokens=turn.usage.prompt_tokens,
                completion_tokens=turn.usage.completion_tokens,
            )
            latency.event(
                "model.finished",
                ok=True,
                elapsed_ms=elapsed_ms(started),
                prompt_tokens=turn.usage.prompt_tokens,
                completion_tokens=turn.usage.completion_tokens,
                tool_count=len(turn.tool_calls),
            )
            return turn

    def apply_insertion() -> bool:
        nonlocal text, tools
        if insertion is None:
            return False
        # 若回合已收到取消信号，保留待插队请求交由外层统一退回暂停队列，不在此直接拒绝。
        if cancel is not None and cancel.is_set():
            return False
        pending_items = insertion.take_pending()
        if not pending_items:
            return False

        accepted: list[tuple[InsertionRequest, str]] = []
        rejected: list[InsertionRequest] = []
        collected_paths: list = []
        preview_messages: list[dict] = list(plan.messages)
        next_tools = tools

        try:
            for item in pending_items:
                supplement = redact_secrets(item.text)
                candidate = {"role": "user", "content": supplement}
                item_paths = document_paths(supplement) if runtime.allow_local_paths else []
                merged_paths = list(dict.fromkeys([*collected_paths, *item_paths]))
                # 每次输入只授权访问该批插入提供的文件路径；同一边界的多条补充按顺序共同校验上下文预算。
                candidate_tools = build_tools(
                    runtime.service,
                    session,
                    config=app_config,
                    timeout=config.tool_timeout,
                    file_paths=merged_paths,
                    evidence=evidence,
                    llm_config=settings.llm_config,
                )
                next_schemas = candidate_tools.schemas() if steps < config.max_tool_steps else []
                if not context.fits_input([*preview_messages, candidate], next_schemas):
                    rejected.append(item)
                    continue
                accepted.append((item, supplement))
                collected_paths = merged_paths
                preview_messages.append(candidate)
                next_tools = candidate_tools

            for item in rejected:
                item.applied = False
                item.finished.set()

            if not accepted:
                return False

            for item, supplement in accepted:
                message = runtime.sessions.append(
                    session,
                    {
                        "type": "message",
                        "id": new_message_id(),
                        "turn_root": message_id,
                        "role": "user",
                        "content": supplement,
                    },
                )
                stamped = _message_from_record(message)
                additional_inputs.append(stamped)
                plan.messages.append(stamped)
                item.applied = True
                item.finished.set()
                if on_inserted is not None:
                    on_inserted(message["id"], supplement)

            text = "\n\n".join(supplement for _, supplement in accepted)
            evidence.invalidate(new_message=True)
            tools = next_tools
            return True
        finally:
            for item in pending_items:
                if not item.finished.is_set():
                    item.applied = False
                    item.finished.set()

    while steps < config.max_tool_steps:
        progress("Waiting for model")
        with insertion.accepting() if insertion is not None else nullcontext():
            turn = request_model(tools.schemas())
        usage.add(turn.usage)
        steps += 1
        record = append_assistant(
            runtime.sessions,
            session,
            turn,
            on_thinking,
            turn_root=message_id,
            attempt_id=attempt_id,
        )
        plan.messages.append(_message_from_record(record))
        if not turn.tool_calls:
            if apply_insertion():
                needs_wrap_up = False
                continue
            final = turn.content
            completed = True
            break
        needs_wrap_up = True
        started = time.monotonic()
        latency.event("tools.started", tool_count=len(turn.tool_calls))
        with insertion.accepting() if insertion is not None else nullcontext():
            results = _journaled_tool_results(journal, tools, turn.tool_calls, on_progress, cancel)
            for index, (call, outcome) in enumerate(results, 1):
                latency.event(
                    "tool.finished", tool_index=index, ok=outcome.ok, elapsed_ms=outcome.duration_ms
                )
                saved = runtime.sessions.append(
                    session,
                    {
                        "type": "tool",
                        "id": new_message_id(),
                        "turn_root": message_id,
                        "attempt_id": attempt_id,
                        "tool_call_id": call.id,
                        "name": call.name,
                        "ok": outcome.ok,
                        "duration_ms": outcome.duration_ms,
                        "content": outcome.content,
                        **({"turn_undo_recorded": True} if journal.has_effects() else {}),
                    },
                )
                plan.messages.append(_message_from_record(saved))
                # 紧接着结果状态发送对应文本，界面即可将二者配对，
                # 无需解析消息正文。
                if on_tool is not None:
                    on_tool(outcome.ok, outcome.content)
                emit(outcome.display)
        latency.event("tools.finished", elapsed_ms=elapsed_ms(started))
        if apply_insertion():
            needs_wrap_up = False

    if not completed:
        progress("Generating final answer")
        if needs_wrap_up:
            wrap_up = {
                "role": "user",
                "content": "已达到工具调用上限。请基于以上信息直接给出最终回答，不要再调用工具。",
                **({"_tool_wrap_up": True} if isinstance(model, LiteLLMChatModel) else {}),
            }
            additional_inputs.append(wrap_up)
            plan.messages.append(wrap_up)
        turn = request_model([])
        usage.add(turn.usage)
        steps += 1
        append_assistant(
            runtime.sessions,
            session,
            turn,
            on_thinking,
            turn_root=message_id,
            attempt_id=attempt_id,
        )
        final = turn.content
        if needs_wrap_up:
            emit("Tool-step limit reached; forced wrap-up")

    if not final.strip():
        raise ChatModelError(
            ErrorMessage.THE_MODEL_RETURNED_NO_VISIBLE_ANSWER_RETRY_OR_SELECT_ANOTHER,
            code="llm_empty_response",
        )

    if runtime.on_title_needed is not None and not session.saved_title():
        try:
            runtime.on_title_needed(session.id)
        except Exception as exc:
            from ....infra.observability.diagnostics import record_event

            record_event("session.title_failed", exc)
    return AgentReply(
        content=final,
        events=events,
        steps=steps,
        compacted=plan.compacted,
        usage=usage,
        estimated_tokens=plan.estimated_tokens,
    )
