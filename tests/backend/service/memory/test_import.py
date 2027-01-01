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
    parse_import,
    split_chunks,
)

pytestmark = pytest.mark.memory


def response(text: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


def service(tmp_path) -> MemoryService:
    config = Config(
        vault=tmp_path / "vault", llm=LLMConfig(), retrieval=RetrievalConfig(method="keyword")
    )
    return MemoryService(config)


def test_parse_import_accepts_valid_payload():
    result = parse_import('{"memories":[{"text":"偏好清淡风味","topic":"preferences"}]}')
    assert len(result.memories) == 1 and result.memories[0].topic == "preferences"


def test_import_extractor_preserves_explicit_context(monkeypatch):
    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "synthetic-key")
    captured = []

    def fake_complete(config, messages, **kwargs):
        captured.extend(messages)
        return response(
            '{"memories":[{"text":"2024年参观合成展馆","context":{"event_time":"2024","location":"合成展馆"}}]}'
        )

    svc_result = ImportExtractor(LLMConfig(), completer=fake_complete).extract("2024年参观合成展馆")
    assert svc_result.memories[0].context.event_time == "2024"
    assert "没有可靠锚点" in captured[0]["content"]


def test_parse_import_rejects_invalid_item():
    with pytest.raises(ExtractorError, match="第 1 条"):
        parse_import('{"memories":[{"text":"x","confidence":1.5}]}')


def test_parse_import_rejects_missing_memories():
    with pytest.raises(ExtractorError, match="memories"):
        parse_import('{"items":[]}')


def test_import_extractor_retries_with_feedback(monkeypatch):
    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "test-key")
    outputs = [
        response("不是 JSON"),
        response('{"memories":[{"text":"瑞幸偏拿铁","topic":"preferences"}]}'),
    ]
    calls = []

    def fake_complete(config, messages, **kwargs):
        calls.append(messages)
        return outputs[len(calls) - 1]

    result = ImportExtractor(LLMConfig(), completer=fake_complete).extract("档案内容")

    assert result.memories[0].text == "瑞幸偏拿铁"
    assert len(calls) == 2
    assert "上一轮输出被拒绝" in calls[1][-1]["content"]


def test_import_extractor_gives_up_after_three_attempts(monkeypatch):
    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "test-key")
    calls = []

    def fake_complete(config, messages, **kwargs):
        calls.append(1)
        return response("还是不是 JSON")

    with pytest.raises(ExtractorError, match="连续 3 次"):
        ImportExtractor(LLMConfig(), completer=fake_complete).extract("档案内容")

    assert len(calls) == 3


def test_import_extractor_requires_api_key():
    with pytest.raises(ExtractorError, match="API Key"):
        ImportExtractor(LLMConfig()).extract("档案内容")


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


def test_import_text_dry_run_writes_nothing(tmp_path):
    svc = service(tmp_path)
    extractor = _StaticResult([Candidate(text="干跑条目", topic="preferences")])
    result = svc.import_text("档案内容", dry_run=True, extractor=extractor)
    assert [item.text for item in result.admitted] == ["干跑条目"]
    assert not svc.store.entries() and not svc.pending()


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


def test_split_chunks_respects_boundaries():
    paragraphs = ["段落一" * 10, "段落二" * 10, "段落三" * 4000]
    chunks = split_chunks("\n\n".join(paragraphs), max_chars=6000)

    assert all(len(chunk) <= 6000 for chunk in chunks)
    assert "".join(chunk.replace("\n\n", "") for chunk in chunks).startswith("段落一")


class _StaticResult:
    def __init__(self, memories: list[Candidate]):
        from syvrio.backend.modules.memory import ExtractionResult

        self.result = ExtractionResult(memories=memories)

    def extract(self, text: str, context: str = "") -> object:
        return self.result


def test_import_extractor_injects_existing_topics(monkeypatch):
    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "test-key")
    captured = {}

    def fake_complete(config, messages, **kwargs):
        captured["user"] = messages[-1]["content"]

        class _Msg:
            content = '{"memories":[]}'

        class _Choice:
            message = _Msg()

        class _Resp:
            choices = [_Choice()]

        return _Resp()

    ImportExtractor(
        LLMConfig(), completer=fake_complete, topics=["preferences", "08-coffee-food-routine"]
    ).extract("内容")
    assert "08-coffee-food-routine" in captured["user"]
    assert "优先归入" in captured["user"]

    ImportExtractor(LLMConfig(), completer=fake_complete).extract("内容")
    assert "已有主题" not in captured["user"]


def test_import_text_passes_store_topics_to_extractor(tmp_path, monkeypatch):
    # 回归：service 注入路径要把 store.topics() 的主题名传给 ImportExtractor。
    import syvrio.backend.modules.memory.service.core as service_module

    captured = {}

    class FakeImportExtractor:
        def __init__(self, config, topics=None):
            captured["topics"] = topics or []

        def extract(self, text, context=""):
            return ExtractionResult(memories=[])

    monkeypatch.setattr(service_module, "ImportExtractor", FakeImportExtractor)
    config = Config(vault=tmp_path / "vault")
    service = MemoryService(config)
    service.initialize_files()
    service.note("既有条目", topic="preferences")

    service.import_text("新内容")

    assert captured["topics"] == [service.store.topics()[0].topic]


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


def test_prepare_import_passes_cancel_and_stops_before_retry(tmp_path, monkeypatch):
    from threading import Event

    from syvrio.backend.infra.llm import GenerationCancelled

    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "synthetic-key")
    cancel = Event()
    seen = []

    class CancellingExtractor:
        def extract(self, text, context="", *, cancel=None):
            seen.append(cancel)
            cancel.set()
            return ExtractionResult(memories=[])

    svc = service(tmp_path)
    with pytest.raises(GenerationCancelled):
        svc.prepare_import("内容", extractor=CancellingExtractor(), cancel=cancel)
    assert seen == [cancel]
