"""记忆模块门面：对外只暴露此处登记的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "AddMemoryRequest": ".api",
    "Assessment": ".models",
    "BackgroundMemory": ".background",
    "CONTEXT_PROMPT": ".service.extractor",
    "Candidate": ".models",
    "CandidateIndex": ".background.maintenance",
    "CorrectionPreview": ".models",
    "Dream": ".background.dream",
    "DreamOutputTruncated": ".background.model",
    "DreamSchedule": ".background.schedule",
    "EditMemoryRequest": ".api",
    "Entry": ".models",
    "ExtractionResult": ".models",
    "ExtractorError": ".service.extractor",
    "FAST_REASONING_LEVELS": ".background.model",
    "IMPORT_PROMPT": ".service.extractor",
    "INFER": ".background.dream",
    "INTERVAL": ".background.maintenance",
    "ImportChunkProgress": ".models",
    "ImportDocument": ".models",
    "ImportExtractor": ".service.extractor",
    "ImportResult": ".models",
    "Inference": ".models",
    "InferenceKind": ".models",
    "InferenceStatus": ".models",
    "JobKey": ".models",
    "JobKind": ".models",
    "LLMExtractor": ".service.extractor",
    "MAX_CANDIDATES": ".models",
    "MAX_DREAM_OUTPUT_TOKENS": ".background.model",
    "MAX_QUERY_TERMS": ".background.maintenance",
    "MAX_SHORTLIST": ".background.maintenance",
    "MESSAGE_OVERHEAD": ".background.model",
    "Maintenance": ".background.maintenance",
    "ManualMemoryRequest": ".api",
    "MemorizeResult": ".service.core",
    "MemoryContext": ".models",
    "MemoryContextPatch": ".models",
    "MemoryCorrection": ".models",
    "MemoryDraft": ".models",
    "MemoryEmotion": ".models",
    "MemoryRevisionConflict": ".service.core",
    "MemoryService": ".service.core",
    "MemoryStatus": ".models",
    "MemoryTargetError": ".service.core",
    "MemoryUpdate": ".models",
    "MemoryUseCases": ".service.use_cases",
    "POSTING_RADIUS": ".background.maintenance",
    "PROFILE": ".background.dream",
    "PROMPT": ".background.context_fill",
    "PairSuggestion": ".models",
    "PendingItem": ".models",
    "ProfileSnapshot": ".models",
    "ProfileSummaryResponse": ".models",
    "ProfileSummaryView": ".models",
    "REVIEW_PROMPT": ".background.distillation",
    "RecallEntry": ".models",
    "RecallRecord": ".models",
    "ReflectionProposal": ".models",
    "ReflectionResponse": ".models",
    "RequestBudget": ".background.model",
    "Result": ".models",
    "Review": ".models",
    "ReviewDecision": ".models",
    "SYSTEM_PROMPT": ".service.extractor",
    "Shortlist": ".models",
    "StaticExtractor": ".service.extractor",
    "TimeRange": ".models",
    "Title": ".models",
    "TopicInfo": ".models",
    "TurnJournal": ".service.turn_undo",
    "TurnUndoError": ".service.turn_undo",
    "UndoEffect": ".models",
    "ask": ".background.model",
    "build_retriever": ".service.core",
    "date_bounds": ".service.temporal",
    "dream_output_ceiling": ".background.model",
    "encode_payload": ".background.model",
    "fast_reasoning_effort": ".background.model",
    "fill": ".background.context_fill",
    "fitting_parts": ".background.model",
    "generate": ".background.titles",
    "get_service": ".service.core",
    "grounded_context": ".service.extractor",
    "matches_context": ".service.temporal",
    "parse_extraction": ".service.extractor",
    "parse_import": ".service.extractor",
    "pending_view": ".service.core",
    "process": ".background.distillation",
    "register_memory_routes": ".api",
    "rename_session": ".background.titles",
    "request": ".background.distillation",
    "resolve_relative": ".service.temporal",
    "source_calendar": ".background.model",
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
