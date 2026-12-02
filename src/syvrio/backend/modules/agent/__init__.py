"""对话智能体模块门面：对外只暴露此处登记的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "AgentReply": ".models",
    "AgentRuntime": ".service.runtime",
    "Arguments": ".models",
    "ATTRIBUTE_RE": ".service.recall",
    "build_system_prompt": ".service.prompts",
    "build_tools": ".service.tools",
    "CancelRequest": ".api",
    "CancelResponse": ".api",
    "ChatProposal": ".models",
    "ChatRequest": ".api",
    "ChatSearch": ".models",
    "CompactionPhase": ".models",
    "cancelled_tool": ".service.registry",
    "COMBINED_QUERY_MAX_CHARS": ".service.recall",
    "Completer": ".service.recall",
    "ContextManager": ".service.context",
    "ContextPlan": ".models",
    "Correction": ".models",
    "direct_recall_field": ".service.recall",
    "document_paths": ".service.file_tools",
    "emotion_sources": ".service.evidence",
    "estimate_tool_tokens": ".service.context",
    "fallback_summary": ".service.summarizer",
    "file_handlers": ".service.file_tools",
    "FOLLOWUP_RE": ".service.recall",
    "InsertRequest": ".api",
    "InsertionRequest": ".models",
    "LLMSummarizer": ".service.summarizer",
    "MECHANISM_PROMPT": ".service.prompts",
    "MEMORY_CUE_RE": ".service.recall",
    "MEMORY_TEMPLATE": ".service.context",
    "memory_references": ".service.recall",
    "PARALLEL_NETWORK_LIMIT": ".service.registry",
    "PARALLEL_TOOLS": ".service.registry",
    "Pending": ".models",
    "ProposalDecision": ".models",
    "ProposalError": ".service.evidence",
    "QUOTA_GUIDANCE": ".service.network_tools",
    "Recall": ".service.memory_tools",
    "RecallContext": ".service.evidence",
    "RecallQuery": ".models",
    "RecallQueryBuilder": ".service.recall",
    "record_to_message": ".service.context",
    "records_to_messages": ".service.context",
    "register_agent_routes": ".api",
    "register_memory_tools": ".service.memory_tools",
    "register_network_tools": ".service.network_tools",
    "ResolveProposals": ".models",
    "ReviewedEvidence": ".models",
    "REWRITE_MAX_TOKENS": ".service.recall",
    "REWRITE_PROMPT": ".service.recall",
    "REWRITE_TIMEOUT": ".service.recall",
    "REWRITTEN_QUERY_MAX_CHARS": ".service.recall",
    "should_auto_recall": ".service.recall",
    "SEARCH_NOTICE": ".service.network_tools",
    "SOUL_MAX_TOKENS": ".service.prompts",
    "Source": ".models",
    "SPARK_REWRITE_MAX_TOKENS": ".service.recall",
    "SUMMARY_MAX_CHARS": ".service.context",
    "SUMMARY_PROMPT": ".service.summarizer",
    "SUMMARY_TEMPLATE": ".service.context",
    "Summarizer": ".service.summarizer",
    "Target": ".models",
    "ThinkingUpdate": ".models",
    "ToolOutcome": ".models",
    "ToolRegistry": ".service.registry",
    "ToolSpec": ".models",
    "Topic": ".models",
    "Transition": ".models",
    "TurnInsertion": ".service.insertion",
    "TurnSettings": ".service.runtime",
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
