from __future__ import annotations

from types import SimpleNamespace

import pytest

from syvrio.backend.infra.config import Config, LLMConfig, RetrievalConfig
from syvrio.backend.modules.memory import (
    Candidate,
    ExtractionResult,
    ExtractorError,
    ImportExtractor,
    MemoryDraft,
    MemoryService,
)

pytestmark = pytest.mark.memory


def response(text: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


def service(tmp_path) -> MemoryService:
    config = Config(
        vault=tmp_path / "vault", llm=LLMConfig(), retrieval=RetrievalConfig(method="keyword")
    )
    return MemoryService(config)


def test_import_extractor_gives_up_after_three_attempts(monkeypatch):
    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "test-key")
    calls = []

    def fake_complete(config, messages, **kwargs):
        calls.append(1)
        return response("还是不是 JSON")

    with pytest.raises(ExtractorError, match="连续 3 次"):
        ImportExtractor(LLMConfig(), completer=fake_complete).extract("档案内容")

    assert len(calls) == 3


def test_import_routes_explicit_questions_and_protects_credentials(tmp_path):
    svc = service(tmp_path)
    existing = svc.note("已经存在的记忆", topic="preferences")
    extractor = _StaticResult(
        [
            Candidate(text="咖啡偏好清淡风味", topic="preferences"),
            Candidate(
                text="当时记录未验证：曾询问茶叶保存",
                topic="learning",
                question="是本人要保存茶叶吗？",
            ),
            Candidate(text="密码是 abcd1234", topic="identity"),
            Candidate(text=existing.text, topic="preferences"),
        ]
    )
    result = svc.import_text("档案内容", extractor=extractor)
    assert [e.text for e in result.admitted] == ["咖啡偏好清淡风味"]
    assert [p.question for p in result.queued] == ["是本人要保存茶叶吗？"]
    assert len(result.duplicates) == len(result.blocked) == 1
    assert len(svc.current_facts()) == 2 and len(svc.pending()) == 1


def test_import_uses_recalled_facts_and_active_questions_for_semantic_review(tmp_path):
    import json

    svc = service(tmp_path)
    old = svc.note("租房预算 4000", topic="housing")
    existing = svc.create_pending(
        MemoryDraft(text="租房地点未定", topic="housing"), "在哪租房？", []
    )

    class Review:
        def extract(self, text, context):
            recalled = json.loads(context)
            assert old.id in {r["id"] for r in recalled["memories"]}
            assert existing.id in {r["id"] for r in recalled["pending"]}
            return ExtractionResult(
                memories=[
                    Candidate(
                        text="租房预算 5000",
                        topic="housing",
                        question="这是否取代原有的预算？",
                        related_ids=[old.id],
                    )
                ]
            )

    result = svc.import_text("租房预算", extractor=Review())
    assert not result.admitted and result.queued[0].related_ids == [old.id]
    assert svc.store.find(old.id).status == "active"


class _StaticResult:
    def __init__(self, memories: list[Candidate]):
        from syvrio.backend.modules.memory import ExtractionResult

        self.result = ExtractionResult(memories=memories)

    def extract(self, text: str, context: str = "") -> object:
        return self.result


def test_import_preview_uses_reviewed_view_during_unrelated_write(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    svc = service(tmp_path)
    entry = svc.note("existing", topic="preferences")
    version = svc.evidence_version(include_pending=True)
    candidates = [
        Candidate(text="new", topic="preferences", question="which?", related_ids=[entry.id])
    ]
    with ThreadPoolExecutor(max_workers=1) as pool, svc.work.write():
        result = pool.submit(svc.apply_import, candidates, version, dry_run=True).result(timeout=5)
    assert [item.related_ids for item in result.queued] == [[entry.id]]
    assert not svc.pending()
    svc.note("changed", topic="preferences")
    with pytest.raises(ValueError, match="changed"):
        svc.apply_import(candidates, version, dry_run=True)


def test_concurrent_pending_content_uses_one_id_and_preserves_source_order(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    svc = service(tmp_path)
    one = svc.note("first", topic="preferences").id
    two = svc.note("second", topic="preferences").id
    draft = MemoryDraft(text="new", topic="preferences")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda ids: svc.create_pending(draft, "which?", ids), ([one, two], [two, one]))
        )
    assert results[0] == results[1]
    assert svc.pending() == [results[0]]
    svc.reject(results[0].id)
    assert svc.create_pending(draft, "which?", [one, two]).id != results[0].id


def test_import_extractor_stops_when_cancel_set_during_request(tmp_path, monkeypatch):
    from threading import Event

    from syvrio.backend.infra.llm import GenerationCancelled

    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "synthetic-key")
    cancel = Event()
    calls = []

    def fake_complete(config, messages, **kwargs):
        calls.append(1)
        cancel.set()
        return response('{"memories":[{"text":"不应写入","topic":"x"}]}')

    with pytest.raises(GenerationCancelled):
        ImportExtractor(LLMConfig(), completer=fake_complete).extract("内容", cancel=cancel)
    assert len(calls) == 1
