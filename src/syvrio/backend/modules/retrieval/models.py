"""记忆检索相关的领域数据类：检索命中。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from syvrio.backend.modules.retrieval.protocols import SearchRecord

__all__ = [
    "SearchHit",
]


class SearchHit(BaseModel):
    id: str = ""
    index_text: str = ""
    text: str
    topic: str
    timestamp: str = ""
    score: float = 0.0
    status: str = "active"
    context: dict[str, str | dict[str, str]] | None = None
    matched_field: str = Field(default="", exclude=True)

    @classmethod
    def from_record(cls, record: SearchRecord, score: float, matched_field: str = "") -> SearchHit:
        return cls(
            id=record.id,
            index_text=record.index_text,
            text=record.text,
            topic=record.topic,
            timestamp=record.timestamp,
            score=round(score, 4),
            matched_field=matched_field,
        )
