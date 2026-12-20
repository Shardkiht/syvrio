"""记忆模块门面：对外只暴露此处登记的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "Assessment": ".models",
    "BackgroundMemory": ".background",
    "BackgroundOutputTruncated": ".background.model",
    "Candidate": ".models",
    "CandidateIndex": ".background.maintenance",
    "DEFAULT_PERSONA": ".service.use_cases",
    "Dream": ".background.dream",
    "DreamOutputTruncated": ".background.model",
    "Entry": ".models",
    "ExtractionResult": ".models",
    "ExtractorError": ".service.extractor",
    "IMPORT_PROMPT": ".prompts",
    "INFER": ".background.dream",
    "INTERVAL": ".background.maintenance",
    "ImportDocument": ".models",
    "ImportExtractor": ".service.extractor",
    "Inference": ".models",
    "JobKey": ".models",
    "LLMExtractor": ".service.extractor",
    "MESSAGE_OVERHEAD": ".background.model",
    "Maintenance": ".background.maintenance",
    "MemoryContext": ".models",
    "MemoryCorrection": ".models",
    "MemoryDraft": ".models",
    "MemoryService": ".service.core",
    "MemoryUpdate": ".models",
    "MemoryUseCases": ".service.use_cases",
    "PROFILE": ".background.dream",
    "PairSuggestion": ".models",
    "PendingItem": ".models",
    "ProfileSummaryResponse": ".models",
    "RecallEntry": ".models",
    "RecallRecord": ".models",
    "ReflectionResponse": ".models",
    "Result": ".models",
    "Review": ".models",
    "ReviewDecision": ".models",
    "SOUL_MAX_TOKENS": ".service.use_cases",
    "SearchHit": ".models",
    "StaticExtractor": ".service.extractor",
    "TimeRange": ".models",
    "Title": ".models",
    "TurnJournal": ".service.turn_undo",
    "TurnUndoError": ".service.turn_undo",
    "ask": ".background.model",
    "build_retriever": ".service.core",
    "encode_payload": ".background.model",
    "ensure_soul_initialized": ".service.use_cases",
    "fast_reasoning_effort": ".background.model",
    "fill": ".background.context_fill",
    "generate": ".background.titles",
    "get_service": ".service.core",
    "grounded_context": ".service.extractor",
    "is_vault_initialized": ".service.use_cases",
    "load_persona": ".service.use_cases",
    "matches_context": ".service.temporal",
    "parse_extraction": ".service.extractor",
    "parse_import": ".service.extractor",
    "pending_view": ".models",
    "process": ".background.distillation",
    "read_soul_document": ".service.use_cases",
    "register_memory_routes": ".api",
    "rename_session": ".background.titles",
    "request": ".background.distillation",
    "resolve_relative": ".service.temporal",
    "save_soul_document": ".service.use_cases",
    "split_chunks": ".service.extractor",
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
