"""对话智能体模块门面：对外只暴露此处登记的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "AgentReply": ".models",
    "AgentRuntime": ".service.runtime",
    "CompactionPhase": ".models",
    "ContextManager": ".service.context",
    "InsertionRequest": ".models",
    "LLMSummarizer": ".service.summarizer",
    "MEMORY_TEMPLATE": ".service.context",
    "Pending": ".models",
    "REWRITE_TIMEOUT": ".service.recall",
    "RecallContext": ".service.evidence",
    "RecallQuery": ".models",
    "RecallQueryBuilder": ".service.recall",
    "SEARCH_NOTICE": ".service.network_tools",
    "SUMMARY_PROMPT": ".service.summarizer",
    "SUMMARY_TEMPLATE": ".service.context",
    "Source": ".models",
    "Target": ".models",
    "ThinkingUpdate": ".models",
    "ToolOutcome": ".models",
    "ToolRegistry": ".service.registry",
    "ToolSpec": ".models",
    "Topic": ".models",
    "TurnInsertion": ".service.insertion",
    "TurnSettings": ".service.runtime",
    "build_tools": ".service.tools",
    "document_paths": ".service.file_tools",
    "estimate_tool_tokens": ".service.context",
    "fallback_summary": ".service.summarizer",
    "file_handlers": ".service.file_tools",
    "memory_references": ".service.recall",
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
