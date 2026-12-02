"""检索模块门面：对外只暴露此处注册的名字，内部结构对调用方不可见。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "Embedder": ".protocols",
    "HybridRetriever": ".repo.hybrid",
    "KeywordRetriever": ".repo.keyword",
    "LocalEmbedder": ".repo.vector",
    "RecordSnapshot": ".protocols",
    "RecordSource": ".protocols",
    "Retriever": ".protocols",
    "SearchHit": ".models",
    "SearchRecord": ".protocols",
    "VectorRetriever": ".repo.vector",
    "register_retrieval_routes": ".api",
    "tokenize": ".repo.keyword",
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
