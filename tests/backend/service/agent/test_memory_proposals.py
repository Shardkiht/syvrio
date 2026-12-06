"""验证写前强制 Recall 门禁：审阅后可完善草稿、直接转 correct 合并、防并发脏写与幂等重试。"""

from __future__ import annotations

import pytest

from syvrio.backend.modules.agent.service.evidence import RecallContext
from syvrio.backend.modules.agent.service.tools import build_tools
from syvrio.backend.modules.sessions.repo.store import SessionStore

pytestmark = pytest.mark.agent


@pytest.fixture
def chat(service):
    sessions = SessionStore(service.paths)
    session = sessions.create()
    sessions.append(
        session, {"type": "message", "role": "user", "id": "user", "content": "合成材料"}
    )
    guard = RecallContext(service)
    guard.begin_model_request()
    return guard, build_tools(service, session, config=service.config, evidence=guard)


def call(tools, name, **args):
    outcome = tools.execute(name, args)
    assert outcome.ok, outcome.content
    return outcome.data


def test_memorize_requires_prior_round_review_and_allows_refining_draft(service, chat):
    guard, tools = chat
    old = service.note("合成观测站备有茶具", topic="drinks")
    review = call(tools, "memorize", topic="drinks", text="合成观测站开始冲泡红茶")
    assert review["status"] == "review_required"
    assert "proposal_id" not in review
    assert old.id in {r["id"] for r in review["results"]}
    # 同一轮内再次调用不得落盘。
    same_round = call(tools, "memorize", topic="drinks", text="合成观测站开始冲泡红茶")
    assert same_round["status"] == "review_required"
    assert len(service.store.entries()) == 1

    # 下一轮允许结合证据完善正文并一步落盘，重复发同一草稿保持幂等。
    guard.begin_model_request()
    refined = {"topic": "drinks", "text": "合成观测站开始冲泡红茶，使用备有茶具。"}
    committed = call(tools, "memorize", **refined)
    assert committed["memory"]["text"] == refined["text"]
    assert call(tools, "memorize", **refined) == committed
    assert len(service.store.entries()) == 2


def test_memorize_review_allows_switching_directly_to_correct_for_recalled_fact(service, chat):
    guard, tools = chat
    old = service.note("合成观测站早饭吃面包", topic="food")
    review = call(tools, "memorize", topic="food", text="合成观测站早饭还配咖啡")
    assert review["status"] == "review_required"
    assert old.id in {r["id"] for r in review["results"]}

    # 审阅发现已有同事件条目后，可直接改调 correct 一步合并，无需额外中间轮次。
    guard.begin_model_request()
    merged = call(
        tools,
        "correct",
        entry_id=old.id,
        text="合成观测站早饭吃面包配咖啡",
        expected_revision=old.revision,
    )
    assert merged["memory"]["id"] == old.id
    assert merged["memory"]["text"] == "合成观测站早饭吃面包配咖啡"
    assert len(service.store.entries()) == 1


def test_concurrent_write_forces_fresh_review_before_commit(service, chat):
    guard, tools = chat
    draft = {"topic": "synthetic", "text": "合成色卡采用蓝色"}
    assert call(tools, "memorize", **draft)["status"] == "review_required"

    guard.begin_model_request()
    outside = service.note("又来了一张合成色卡", topic="synthetic")
    refreshed = call(tools, "memorize", **draft)
    assert refreshed["status"] == "review_required"
    assert outside.id in {r["id"] for r in refreshed["results"]}
    assert len(service.store.entries()) == 1

    guard.begin_model_request()
    committed = call(tools, "memorize", **draft)
    assert committed["memory"]["text"] == draft["text"]
    assert len(service.store.entries()) == 2


def test_resolve_memory_proposals_tool_is_removed_and_new_message_resets_gate(service, chat):
    guard, tools = chat
    assert not tools.execute("resolve_memory_proposals", {"decisions": []}).ok
    draft = {"topic": "care", "text": "合成角色冬季使用护理膏", "question": "使用频率？"}
    assert call(tools, "create_pending", **draft)["status"] == "review_required"
    guard.invalidate(new_message=True)
    guard.begin_model_request()
    # 新用户消息开始后，上一轮未落盘的草稿必须重新审阅。
    assert call(tools, "create_pending", **draft)["status"] == "review_required"
    assert not service.pending()
