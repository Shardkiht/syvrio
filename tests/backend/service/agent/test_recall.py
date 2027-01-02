from __future__ import annotations

from types import SimpleNamespace

import pytest

from syvrio.backend.infra.config import LLMConfig
from syvrio.backend.modules.chat.service.recall import RecallQueryBuilder

pytestmark = pytest.mark.agent


def response(text: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


def builder(**kwargs) -> RecallQueryBuilder:
    return RecallQueryBuilder(LLMConfig(), rewrite=False, **kwargs)


def test_followup_uses_recent_context():
    query = builder().build("那附近便宜吗", ["我在看滨江的房子"])

    assert "滨江" in query.text
    assert "那附近便宜吗" in query.text
    assert query.cue is False


def test_memory_cue_marks_cue_and_uses_context():
    query = builder().build("你还记得我的咖啡偏好吗", ["我之前喜欢清淡风味"])

    assert query.cue is True
    assert "清淡" in query.text


def test_plain_question_uses_current_text_only():
    query = builder().build("今天适合跑步吗", ["我在看滨江的房子"])

    assert query.text == "今天适合跑步吗"


def test_greeting_ignores_recent_context():
    query = builder().build("你好", ["我在看滨江的房子"])

    assert query.text == "你好"


def test_rewrite_uses_llm(monkeypatch):
    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "test-key")
    calls = []

    def fake_complete(config, messages, **kwargs):
        calls.append((messages, kwargs))
        return response("滨江 租房 房源 预算")

    query = RecallQueryBuilder(LLMConfig(), rewrite=True, completer=fake_complete).build(
        "那附近便宜吗", ["我在看滨江的房子"]
    )

    assert query.text == "滨江 租房 房源 预算"
    assert query.rewritten is True
    assert query.original == "那附近便宜吗"
    assert calls
    assert "同义词" in calls[0][0][0]["content"]


def test_rewrite_is_skipped_without_api_key():
    calls = []

    def should_not_run(*args, **kwargs):
        calls.append(True)
        return response("should not run")

    query = RecallQueryBuilder(LLMConfig(), rewrite=True, completer=should_not_run).build(
        "那附近便宜吗", ["我在看滨江的房子"]
    )

    assert calls == []
    assert "滨江" in query.text


def test_rewrite_falls_back_to_combined_text(monkeypatch):
    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "test-key")

    def fail(*args, **kwargs):
        raise RuntimeError("offline")

    query = RecallQueryBuilder(LLMConfig(), rewrite=True, completer=fail).build(
        "那附近便宜吗", ["我在看滨江的房子"]
    )

    assert "滨江" in query.text
    assert query.rewritten is False
    assert query.original == "那附近便宜吗"


def test_identity_question_can_rewrite_on_first_turn(monkeypatch):
    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "test-key")
    calls = []

    def complete(config, messages, **kwargs):
        calls.append(kwargs)
        return response("姓名 个人身份")

    query = RecallQueryBuilder(LLMConfig(provider="spark"), completer=complete).build(
        "你知道我是谁吗", []
    )
    assert query.text == "姓名 个人身份"
    assert query.original == "你知道我是谁吗"
    assert query.rewritten
    assert len(calls) == 1


def test_slow_rewrite_returns_original_before_request_finishes(monkeypatch):
    from threading import Event

    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "test-key")
    monkeypatch.setattr("syvrio.backend.modules.chat.service.recall.REWRITE_TIMEOUT", 0.1)
    release = Event()
    completed = Event()
    configs = []

    def slow(config, *args, **kwargs):
        configs.append(config)
        try:
            release.wait(3)
            return response("姓名")
        finally:
            completed.set()

    try:
        cfg = LLMConfig(provider="spark", timeout=60, num_retries=2)
        query = RecallQueryBuilder(cfg, completer=slow).build("我叫什么名字", [])
        assert query.text == query.original == "我叫什么名字"
        assert query.rewrite_timed_out and not completed.is_set()
        assert configs and configs[0].timeout == 0.1
        assert configs[0].num_retries == 0
        assert cfg.timeout == 60 and cfg.num_retries == 2
    finally:
        release.set()
        completed.wait(2)


@pytest.mark.parametrize(
    "text,recent,expected",
    [
        ("你好", [], False),
        ("帮我解释 Python", [], False),
        ("帮我翻译这句话", [], False),
        ("搜索 https://example.com", [], False),
        ("HTTP 是什么", [], False),
        ("我喜欢什么饮料", [], True),
        ("你还记得上次的计划吗", [], True),
        ("那应该怎么选", ["我的预算有限"], True),
        ("那怎么用", ["解释 Python"], False),
    ],
)
def test_automatic_recall_gate(text, recent, expected):
    from syvrio.backend.modules.chat.service.recall import should_auto_recall

    assert should_auto_recall(text, recent) is expected


def test_rewrite_and_auto_recall_respond_to_cancel_and_accept_var_kwargs(monkeypatch):
    import time
    from threading import Event, Thread

    from syvrio.backend.infra.config import ChatConfig
    from syvrio.backend.infra.llm import GenerationCancelled
    from syvrio.backend.modules.chat.service.recall import _accepts_cancel, auto_recall

    monkeypatch.setattr(LLMConfig, "api_key", lambda self: "test-key")
    entered, release = Event(), Event()

    def slow(*_args, **_kwargs):
        entered.set()
        release.wait(5)
        return response("姓名")

    cancel = Event()

    def trigger():
        assert entered.wait(2)
        cancel.set()

    Thread(target=trigger, daemon=True).start()
    started = time.monotonic()
    try:
        with pytest.raises(GenerationCancelled):
            RecallQueryBuilder(
                LLMConfig(), rewrite=True, rewrite_timeout=5.0, completer=slow
            ).build("我叫什么名字", [], cancel=cancel)
        assert time.monotonic() - started < 1.5
    finally:
        release.set()

    # _accepts_cancel 兼容 **kwargs 与不可内省 callable；auto_recall 在 recall 前检查取消。
    assert _accepts_cancel(lambda query, limit, **kwargs: []) is True
    assert _accepts_cancel(dict) is False

    seen: list[dict] = []

    class FakeService:
        def current_field(self, field):
            return None

        def recall(self, query, limit, **kwargs):
            seen.append(kwargs)
            return []

    class FakeSession:
        def user_texts(self):
            return ["我喜欢什么"]

    live_cancel = Event()
    auto_recall(
        FakeService(),
        FakeSession(),
        "我喜欢什么",
        ChatConfig(auto_recall=3),
        RecallQueryBuilder(LLMConfig(), rewrite=False),
        cancel=live_cancel,
    )
    assert seen == [{"cancel": live_cancel}]

    cancelled = Event()
    cancelled.set()
    with pytest.raises(GenerationCancelled):
        auto_recall(
            FakeService(),
            FakeSession(),
            "我喜欢什么",
            ChatConfig(auto_recall=3),
            RecallQueryBuilder(LLMConfig(), rewrite=False),
            cancel=cancelled,
        )
