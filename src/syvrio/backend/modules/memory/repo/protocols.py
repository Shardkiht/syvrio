"""记忆抽取契约：抽取器需提供的能力。"""

from __future__ import annotations

from typing import Protocol

from syvrio.backend.modules.memory.models import ExtractionResult

__all__ = [
    "Extractor",
]


class Extractor(Protocol):
    def extract(self, text: str, context: str = "") -> ExtractionResult: ...
