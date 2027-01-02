from __future__ import annotations

import json
import os

import pytest

from evals import memory_eval, short_facts_eval
from evals.retrieval_eval import load_data
from evals.sandbox import eval_environment
from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.persistence.paths import bind_runtime
from syvrio.backend.modules.memory.repo.store import MemoryStore

pytestmark = pytest.mark.memory


@pytest.mark.parametrize("case", memory_eval.CASES, ids=lambda case: case.name)
def test_synthetic_memory_regression(case, tmp_path):
    assert memory_eval.run_case(case, tmp_path / "synthetic") is None


def test_contextual_recall_synthetic_comparison(tmp_path):
    result = memory_eval.run_contextual_eval(tmp_path / "contextual")
    assert result["contextual"] == {"Recall@1": 1.0, "Hit@3": 1.0, "Hit@5": 1.0, "MRR@5": 1.0}
    assert result["baseline"]["Recall@1"] < result["contextual"]["Recall@1"]
    assert result["baseline"]["MRR@5"] < result["contextual"]["MRR@5"]


def test_evaluation_preserves_inherited_runtime_and_vault(tmp_path, monkeypatch):
    outside = SyvrioPaths(tmp_path / "existing-vault", tmp_path / "existing-runtime")
    bind_runtime(outside)
    existing = {
        "SYVRIO_VAULT": outside.vault_dir,
        "SYVRIO_RUNTIME": outside.runtime_dir,
        "SYVRIO_CONFIG": tmp_path / "existing-config.toml",
    }
    for key, path in existing.items():
        monkeypatch.setenv(key, str(path))
    index = outside.vault_dir / "syvrio.sqlite3"
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_bytes(b"synthetic index")
    binding = outside.state_dir / "vault-binding.json"
    previous = binding.read_bytes()

    for name in ("first", "second"):
        root = tmp_path / name
        assert memory_eval.run_case(memory_eval.CASES[0], root) is None
        current = json.loads((root / "runtime/state/vault-binding.json").read_bytes())
        assert current["vault"] == str((root / "vault").resolve())
    memory_eval.run_contextual_eval(tmp_path / "filters")
    with pytest.raises(RuntimeError), eval_environment(tmp_path / "failing"):
        raise RuntimeError
    assert all(os.environ[key] == str(path) for key, path in existing.items())
    assert index.read_bytes() == b"synthetic index"
    assert binding.read_bytes() == previous
    assert list(outside.vault_dir.iterdir()) == [index]


def test_short_field_legacy_scores_each_frozen_question_with_all_targets(tmp_path):
    with eval_environment(tmp_path) as vault:
        short_facts_eval.seed_vault(vault, short_fields=False)
        ids = {entry.id for entry in MemoryStore(vault).entries()}
    cases = short_facts_eval.legacy_cases()
    _, frozen = load_data()
    assert len(cases) == len({query for query, _ in cases}) == len(frozen)
    assert any(len(targets) > 1 for _, targets in cases)
    assert all(targets and targets <= ids for _, targets in cases)
    assert not any(ident.startswith("short-") for ident in ids)
