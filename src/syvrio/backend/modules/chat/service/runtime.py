"""对话运行时协调器：管理会话生命周期、模型热切换、上下文计量与回合入口。"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from copy import copy
from dataclasses import asdict, replace
from threading import Event, Lock

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.llm import GenerationCancelled, LiteLLMChatModel
from syvrio.backend.infra.llm.models import AssistantTurn
from syvrio.backend.infra.llm.protocols import ChatModel
from syvrio.backend.modules.chat.models import (
    AgentReply,
    CompactionPhase,
    ExtraTurnInput,
    ThinkingUpdate,
)
from syvrio.backend.modules.memory import MemoryService, rename_session
from syvrio.backend.modules.sessions import Session, SessionGateway

from ....infra.config import (
    ChatConfig,
    Config,
    LLMConfig,
    credential_revision,
    load_config,
)
from ....infra.llm.catalog import effective_context_window
from ....infra.observability.latency import track_turn
from ....infra.persistence import new_attempt_id
from ....infra.persistence.attachments import AttachmentBatch
from ....infra.security.secrets import redact_secrets
from .context import ContextManager, estimate_tool_tokens
from .insertion import TurnInsertion
from .prompts import build_runtime_system_prompt
from .recall import RecallQueryBuilder
from .summarizer import LLMSummarizer, Summarizer
from .tools import build_tools
from .turn_runner import append_assistant, run_turn
from .turn_undo import undo_turn

_PROFILE_ERROR_SINK: ContextVar[Callable[[str], None] | None] = ContextVar(
    "syvrio_profile_error_sink", default=None
)


class TurnSettings:
    """单回合快照的运行态服务句柄集合。"""

    __slots__ = ("model", "llm_config", "context", "recall_queries")

    def __init__(
        self,
        model: ChatModel,
        llm_config: LLMConfig,
        context: ContextManager,
        recall_queries: RecallQueryBuilder,
    ) -> None:
        self.model = model
        self.llm_config = llm_config
        self.context = context
        self.recall_queries = recall_queries


class AgentRuntime:
    def __init__(
        self,
        service: MemoryService,
        model: ChatModel,
        sessions: SessionGateway,
        *,
        summarizer: Summarizer | None = None,
        config: ChatConfig | None = None,
    ):
        self.service = service
        self.app_config = service.config
        self.config_path = service.config_path
        self.model = model
        self.model_config = service.config.llm
        self.sessions = sessions
        self.config = config or service.config.chat
        self.recall_queries = RecallQueryBuilder(
            service.config.llm,
            rewrite=self.config.recall_rewrite,
            context_turns=self.config.recall_context_turns,
            rewrite_timeout=self.config.rewrite_timeout,
        )
        self.on_distillation: Callable[[str, str | None], None] | None = None
        self.on_title_needed: Callable[[str], None] | None = None
        self.summarizer = summarizer or LLMSummarizer(service.config.llm)
        self.context = ContextManager(
            self.config,
            self.summarizer,
            sessions,
            request_distillation=self._request_distillation,
            model_config=model.config if isinstance(model, LiteLLMChatModel) else None,
            attachments_dir=service.paths.attachments_dir,
        )
        self._selection: str | Session | None = None
        self._selection_lock = Lock()
        self.last_plan = None
        self.last_plan_session: str | None = None
        self._meter_tools: tuple[tuple[dict, dict, int], int] | None = None
        self._closed = False
        # 请求进行中的会话与被延迟打关闭标记的会话（切换不阻塞生成）。
        self._active_ask: Session | None = None
        self._deferred_close: Session | None = None
        self.allow_local_paths = True

    def start(self) -> None:
        """进入新对话。会话文件在第一条消息发送时才创建。"""
        self.session = None
        self.last_plan = None
        self.last_plan_session = None
        self._closed = False

    def turn_settings(self) -> TurnSettings:
        context = copy(self.context)
        window = effective_context_window(self.app_config.llm, self.config.context_window)
        context.config = replace(self.config, context_window=window)
        return TurnSettings(self.model, self.model_config, context, self.recall_queries)

    @property
    def session(self) -> Session | None:
        """仅返回已装载的工作会话，后台查询不能因为读取此属性而装载历史。"""
        selected = self._selection
        return selected if isinstance(selected, Session) else None

    @session.setter
    def session(self, value: Session | None) -> None:
        with self._selection_lock:
            self._selection = value

    @property
    def session_id(self) -> str | None:
        selected = self._selection
        return selected.id if isinstance(selected, Session) else selected

    def browse(self, session_id: str) -> None:
        if self.session_id == session_id:
            return
        self.close(distill=False)
        with self._selection_lock:
            self._selection = session_id
        self.last_plan = None
        self.last_plan_session = None
        self._closed = False

    def ensure_session(self) -> Session:
        selected = self._selection
        if isinstance(selected, Session):
            return selected
        if selected is None:
            self.session = created = self.sessions.create()
            self._closed = False
            return created
        # 只在业务操作确实需要历史时装载；并发请求必须共享同一工作对象。
        loaded = self.sessions.load_snapshot(selected)
        with self._selection_lock:
            if self._selection == selected:
                self._selection = loaded
            if isinstance(self._selection, Session) and self._selection.id == selected:
                return self._selection
        raise RuntimeError(ErrorMessage.THE_SESSION_CHANGED_WHILE_IT_WAS_BEING_LOADED)

    @property
    def has_session(self) -> bool:
        return self._selection is not None

    def resume(self, session_id: str, *, close_current: bool = False) -> Session:
        with self.service.work.write():
            if close_current and self.session is not None and self.session.id == session_id:
                return self.session
            active = self._active_ask
            session = (
                active
                if active is not None and active.id == session_id
                else self.sessions.load_snapshot(session_id)
            )
            if close_current:
                self.close(distill=False)
            if self._deferred_close is session:
                self._deferred_close = None
            self.session = session
            self.last_plan = None
            self.last_plan_session = None
            self._closed = False
            return session

    def reload_llm(self, config: Config | None = None) -> None:
        """配置变更后热更新聊天模型和摘要器，不重启会话。

        默认从 service 记住的配置路径重读；调用方持有新配置对象时直接传入，
        避免落盘与重读之间的竞态把切换回滚。
        """
        if config is None:
            path = self.config_path
            config = load_config(path) if path else load_config()
        self.app_config.llm = config.llm
        self.app_config.chat = config.chat
        self.model = LiteLLMChatModel(config.llm)
        self.model_config = config.llm
        self.summarizer = LLMSummarizer(config.llm)
        self.config = config.chat
        self.recall_queries = RecallQueryBuilder(
            config.llm,
            rewrite=config.chat.recall_rewrite,
            context_turns=config.chat.recall_context_turns,
            rewrite_timeout=config.chat.rewrite_timeout,
        )
        self.context.model_config = config.llm
        self.context.config = config.chat
        self.context.summarizer = self.summarizer

    @property
    def model_label(self) -> str:
        return f"{self.app_config.llm.provider}/{self.app_config.llm.model}"

    @property
    def current(self) -> Session:
        if not self.has_session:
            raise RuntimeError(ErrorMessage.THE_SESSION_HAS_NOT_STARTED)
        return self.ensure_session()

    def ask(
        self,
        text: str,
        *,
        session: Session | None = None,
        turn_settings: TurnSettings | None = None,
        attachments: AttachmentBatch | None = None,
        replace_message_id: str | None = None,
        retry_turn_root: str | None = None,
        attempt_id: str | None = None,
        delivery: tuple[str, int] | None = None,
        extra_inputs: list[ExtraTurnInput] | None = None,
        on_session: Callable[[Session], None] | None = None,
        on_user_message: Callable[[str], None] | None = None,
        on_event: Callable[[str], None] | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[ThinkingUpdate], None] | None = None,
        on_progress: Callable[[str], None] | None = None,
        on_tool: Callable[[bool, str | None], None] | None = None,
        on_compaction: Callable[[CompactionPhase], None] | None = None,
        cancel: Event | None = None,
        insertion: TurnInsertion | None = None,
        on_inserted: Callable[[str, str], None] | None = None,
    ) -> AgentReply:
        """执行一轮对话。

        session 显式传入时（后台/排队任务）所有读写都绑定该会话，不触碰
        self.session——切换会话不影响进行中的请求；否则使用当前会话。
        """
        text = redact_secrets(text.strip())
        if retry_turn_root is None and not text and not (attachments and attachments.files):
            raise ValueError(ErrorMessage.MESSAGE_CANNOT_BE_EMPTY)
        settings = turn_settings or self.turn_settings()
        attempt_id = attempt_id or new_attempt_id()
        turn_meta: dict[str, str | None] = {
            "turn_root": retry_turn_root,
            "attempt_id": attempt_id,
        }
        with self.service.work.write():
            if session is None:
                session = self.ensure_session()
            self._active_ask = session
        try:
            if on_session is not None:
                on_session(session)
            with track_turn(cancel) as latency:
                return run_turn(
                    self,
                    session,
                    text,
                    on_event,
                    on_delta,
                    on_progress,
                    cancel,
                    latency,
                    on_user_message,
                    on_thinking,
                    on_tool,
                    on_compaction,
                    insertion,
                    on_inserted,
                    attachments,
                    settings=settings,
                    replace_message_id=replace_message_id,
                    retry_turn_root=retry_turn_root,
                    attempt_id=attempt_id,
                    turn_meta=turn_meta,
                    delivery=delivery,
                    extra_inputs=extra_inputs,
                )
        except GenerationCancelled as exc:
            partial = getattr(exc, "partial_content", "")
            append_assistant(
                self.sessions,
                session,
                AssistantTurn(
                    content=partial,
                    reasoning_content=getattr(exc, "partial_reasoning", ""),
                ),
                on_thinking,
                interrupted=True,
                turn_root=turn_meta.get("turn_root"),
                attempt_id=turn_meta.get("attempt_id"),
            )
            raise
        finally:
            with self.service.work.write():
                self._active_ask = None
                deferred = self._deferred_close
                self._deferred_close = None
                if deferred is session:
                    self._request_distillation(session.id, session.last_user_message_id())
                    self.sessions.append(session, {"type": "closed"})

    def force_compact(
        self, on_compaction: Callable[[CompactionPhase], None] | None = None
    ) -> list[str]:
        if not self.has_session:
            return ["This session has no records to compact."]
        context = self.turn_settings().context
        plan = context.prepare(
            self.current,
            self._system_prompt(),
            "",
            on_compaction=on_compaction,
            tool_tokens=self._ordinary_tool_tokens(self.current),
        )
        if plan.compacted:
            return plan.events
        if plan.estimated_tokens < context.trigger_tokens:
            return [
                f"Context usage is {plan.estimated_tokens:,} tokens. "
                f"Compaction starts at {context.trigger_tokens:,} tokens."
            ]
        return ["There is no new conversation history to summarize."]

    def _request_distillation(self, session_id: str, through: str | None) -> None:
        if self.on_distillation is not None and through is not None:
            try:
                self.on_distillation(session_id, through)
            except Exception as exc:
                from ....infra.observability.diagnostics import record_event

                record_event("catchup.failed", exc)

    def close(self, distill: bool = True) -> dict:
        """将剩余工作加入队列，切换或退出时无需等待记忆提取。"""
        result = {"admitted": 0, "queued": 0, "duplicates": 0, "blocked": 0, "error": None}
        session_id = self.session_id
        if session_id is None or self._closed:
            return result
        session = self.session
        if session is None:
            latest = self.sessions.close_browsed(session_id)
            if not distill or self.config.extract_on_exit:
                self._request_distillation(session_id, latest)
        elif self._active_ask is not None and session.id == self._active_ask.id:
            self._deferred_close = self._active_ask
        else:
            self.sessions.append(session, {"type": "closed"})
            if not distill or self.config.extract_on_exit:
                self._request_distillation(session.id, session.last_user_message_id())
        self._closed = True
        return result

    def status(self) -> dict:
        session = self.current
        summary = session.latest_summary() or {}
        return {
            "session_id": session.id,
            "title": session.title(),
            "model": self.model_label,
            "retrieval": self.service.active_retrieval_mode(),
            "messages": len(session.messages),
            "records": len(session.records),
            "summaries": sum(1 for record in session.records if record.get("type") == "summary"),
            "summary_chars": len(session.summary_text()),
            "covered_records": session.covered_records(),
            "estimated_tokens": session.estimated_tokens(),
            "context_window": self.config.context_window,
            "pending": len(self.service.pending()),
            "last_summary_at": summary.get("at", ""),
        }

    def summary_text(self) -> str:
        return self.current.summary_text()

    def context_usage(self) -> int:
        """当前会话的上下文占用；无会话或尚未发送消息时为 0。"""
        if not self.has_session:
            return 0
        return self.estimate_usage(self.current)

    def estimate_usage(
        self,
        session: Session,
        context: ContextManager | None = None,
        *,
        active_message_id: str | None = None,
    ) -> int:
        return (context or self.context).estimate_usage(
            session,
            self._system_prompt(),
            self._ordinary_tool_tokens(session),
            active_message_id=active_message_id,
        )

    def estimate_saved_usage(
        self, session_id: str, context: ContextManager, *, active_message_id: str | None
    ) -> int:
        # 计量只读取工具规格，绑定的会话仅在工具真正执行时才需要装载。
        return context.estimate_saved_usage(
            session_id,
            self._system_prompt(),
            self._ordinary_tool_tokens(lambda: self.sessions.load(session_id)),
            active_message_id=active_message_id,
        )

    def _ordinary_tool_tokens(self, session: Session | Callable[[], Session]) -> int:
        # 附件和文件工具的授权仅对单次输入有效。空闲时，
        # 用下一次普通请求估算会话的上下文用量。
        settings = self._tool_settings()
        cached = self._meter_tools
        if cached is None or cached[0] != settings:
            tools = build_tools(
                self.service, session, config=self.app_config, timeout=self.config.tool_timeout
            )
            cached = self._meter_tools = settings, estimate_tool_tokens(tools.schemas())
        return cached[1]

    def _tool_settings(self) -> tuple[dict, dict, int, int]:
        # 工具规格还取决于凭据：缺少必需 Key 的供应商不会进入工具的 providers 枚举，
        # 所以换 Key 后也要重新估算工具占用的上下文。
        config = self.app_config
        return (
            asdict(config.search),
            asdict(config.fetch),
            config.retrieval.default_limit,
            credential_revision(),
        )

    def rename(self, title: str) -> None:
        rename_session(self.sessions, self.current, title)

    def undo(
        self,
        session: Session | None = None,
        message_id: str | None = None,
        *,
        expected_latest: str | None = None,
        replacement: dict | None = None,
    ) -> str | None:
        """撤销指定会话的一轮用户消息；默认当前会话最后一条用户消息。

        传入 message_id 时校验该条消息所属回合。编辑重发时在同一事务中保存替代消息。
        """
        target_session = session or self.current
        result = undo_turn(
            self.service,
            self.sessions,
            target_session,
            message_id,
            expected_latest=expected_latest,
            replacement=replacement,
        )
        if result is not None and self.session is not None and target_session.id == self.session.id:
            self.last_plan = None
            self.last_plan_session = None
        return result

    def _system_prompt(self) -> str:
        try:
            profile = self.service.profile.read_text()
        except (ValueError, OSError):
            profile = ""
            sink = _PROFILE_ERROR_SINK.get()
            if sink is not None:
                sink("画像读取失败，本轮仅使用事实记忆。")
        return build_runtime_system_prompt(
            self.app_config.vault,
            search_enabled=self.app_config.search.enabled,
            profile=profile,
        )
