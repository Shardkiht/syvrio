from __future__ import annotations

import pytest

from evals.conversation_recall_eval import (
    RecordingModel,
    evaluate,
    evidence_score,
)
from syvrio.backend.modules.chat.service.context import MEMORY_TEMPLATE
from syvrio.backend.modules.chat.service.recall import memory_references
from syvrio.backend.modules.memory import RecallEntry
from syvrio.backend.modules.memory.retrieval import vector


def test_conflicts_and_unanswerable_cases_score_only_labeled_evidence():
    case = {"required": ["one", "two"], "forbidden": ["near-match"]}
    score = evidence_score(case, ["one", "near-match", "two"])
    assert score["all_required"] and not score["forbidden_before_target"]
    assert score["forbidden_before_all_evidence"]
    missing = evidence_score(case, ["near-match"])
    assert not missing["all_required"] and missing["forbidden_before_target"]
    neutral = evidence_score({"required": [], "forbidden": ["near-match"]}, ["related-context"])
    assert neutral["target_first"] is None and neutral["forbidden_hits"] == []


def test_hybrid_run_rejects_results_even_after_embedding_recovers(monkeypatch):
    queries = []

    def intermittent_query(self, text):
        queries.append(text)
        if len(queries) == 1:
            raise RuntimeError("Synthetic query embedding failure")
        return [1.0, 0.0]

    monkeypatch.setattr(vector, "RETRY_COOLDOWN_SECONDS", 0)
    monkeypatch.setattr(vector.LocalEmbedder, "available", staticmethod(lambda: True))
    monkeypatch.setattr(
        vector.LocalEmbedder, "embed", lambda self, texts: [[1.0, 0.0]] * len(texts)
    )
    monkeypatch.setattr(vector.LocalEmbedder, "embed_query", intermittent_query)
    with pytest.raises(RuntimeError, match="embedding degraded"):
        evaluate("hybrid")
    assert len(queries) > 1


@pytest.mark.parametrize(
    ("records", "error"),
    [
        ([("one", "text")], None),
        ([("missing", "text")], "frozen text"),
        ([("one", "changed")], "frozen text"),
        ([("one", "text"), ("one", "text")], "Duplicate recall evidence ID"),
    ],
)
def test_auto_injected_evidence_is_verified_from_the_model_message(records, error):
    model = RecordingModel({"one": "text"})
    entries = [RecallEntry(id=key, topic="samples", text=value) for key, value in records]
    message = {"role": "user", "content": MEMORY_TEMPLATE.format(memory_references(entries))}
    if error:
        with pytest.raises(ValueError, match=error):
            model.chat([message], [])
    else:
        model.chat([message], [])
        assert model.ids == ["one"]
