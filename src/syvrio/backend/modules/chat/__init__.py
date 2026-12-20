"""对话模块门面：合并多轮调度编排与单轮智能体推理，对外只暴露此处登记的名字。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "AgentReply": ".models",
    "AgentRuntime": ".service.runtime",
    "CommandExecutor": ".protocols",
    "CommandResult": ".models",
    "CompactionPhase": ".models",
    "ContextLimits": ".models",
    "ContextManager": ".service.context",
    "ConversationDirectory": ".directory",
    "ConversationOwner": ".protocols",
    "ConversationScheduler": ".scheduling",
    "ConversationTurn": ".turns",
    "ConversationUseCases": ".conversation",
    "InsertionRequest": ".models",
    "LLMSummarizer": ".service.summarizer",
    "MEMORY_TEMPLATE": ".service.context",
    "MessageAttachment": ".models",
    "MessageEdit": ".models",
    "Pending": ".models",
    "QueueSnapshot": ".models",
    "QueuedItem": ".models",
    "QueuedLine": ".conversation",
    "REWRITE_TIMEOUT": ".service.recall",
    "RecallContext": ".service.evidence",
    "RecallQuery": ".models",
    "RecallQueryBuilder": ".service.recall",
    "SAFE_COMMANDS": ".conversation",
    "SEARCH_NOTICE": ".service.network_tools",
    "SUMMARY_PROMPT": ".service.prompts",
    "SUMMARY_TEMPLATE": ".service.context",
    "SessionSnapshot": ".models",
    "Source": ".models",
    "Submission": ".models",
    "SwitchResult": ".models",
    "Target": ".models",
    "ThinkingUpdate": ".models",
    "ToolOutcome": ".models",
    "ToolRegistry": ".service.registry",
    "ToolSpec": ".models",
    "Topic": ".models",
    "TurnCallbacks": ".models",
    "TurnEvent": ".models",
    "TurnEvents": ".turns",
    "TurnInsertion": ".service.insertion",
    "TurnRegistry": ".turns",
    "TurnResult": ".models",
    "TurnSettings": ".service.runtime",
    "UndoOutcome": ".models",
    "build_tools": ".service.tools",
    "document_paths": ".service.file_tools",
    "estimate_tool_tokens": ".service.context",
    "fallback_summary": ".service.summarizer",
    "file_handlers": ".service.file_tools",
    "memory_references": ".service.recall",
    "next_turn_id": ".turns",
    "records_to_messages": ".service.context",
    "register_agent_routes": ".api",
    "register_network_tools": ".service.network_tools",
    "should_auto_recall": ".service.recall",
}
__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))
