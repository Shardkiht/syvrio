from __future__ import annotations

import json
import math

import pytest

from evals.recall_gold_eval import DATA, build_fixture, score

pytestmark = pytest.mark.retrieval


def test_evidence_coverage_does_not_double_count_two_sources_for_one_fact():
    catalog = {"a": "location", "b": "location", "c": "colour", "d": "former", "n": None}
    case = {"required": ["location", "colour"], "misleading": ["former"]}
    row = score(case, ["d", "a", "b", "n"], catalog, 7)
    assert row["precision_at_k"] == 2 / 7
    assert row["precision_returned"] == 2 / 4
    assert row["recall_at_k"] == 2 / 3
    assert row["fact_coverage"] == 0.5
    assert row["missing_slots"] == ["colour"]
    assert not row["complete"]
    assert (row["first_misleading"], row["first_relevant"]) == (1, 2)
    assert row["ndcg_at_k"] == pytest.approx(
        (1 / math.log2(3) + 0.5) / (1 + 1 / math.log2(3) + 0.5)
    )
    empty = score({"required": [], "misleading": ["former"]}, ["n"], catalog, 7)
    assert empty["first_misleading"] is None
    assert "recall_at_k" not in empty


def test_frozen_labels_are_grounded_in_the_corpus():
    data = json.loads(DATA.read_bytes())
    build_fixture(data)
    data["cases"][0]["required"].append("missing slot")
    with pytest.raises(ValueError, match="evidence labels"):
        build_fixture(data)
    data["cases"][0]["required"].pop()
    data["alternative_records"][0][1] = "A conflicting value"
    with pytest.raises(ValueError, match="not grounded"):
        build_fixture(data)
