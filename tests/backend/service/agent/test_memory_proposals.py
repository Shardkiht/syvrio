"""验证写前强制 Recall 门禁：审阅后可完善草稿、直接转 correct 合并、防并发脏写与幂等重试。"""

from __future__ import annotations

import pytest

from syvrio.backend.modules.chat.service.evidence import RecallContext
from syvrio.backend.modules.chat.service.tools import build_tools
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

    # 审阅发现已有跨会话条目后，可直接改调 correct 一步替换（新建替代条目 + 弃用原条目）。
    guard.begin_model_request()
    merged = call(
        tools,
        "correct",
        memory_id=old.id,
        text="合成观测站早饭吃面包配咖啡",
        expected_revision=old.revision,
    )
    assert merged["memory"]["id"] != old.id
    assert merged["memory"]["text"] == "合成观测站早饭吃面包配咖啡"
    assert service.store.find(old.id).status == "deprecated"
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


def test_same_session_correct_updates_in_place_without_draft_history_and_skips_extra_recall(
    service,
):
    from syvrio.backend.modules.memory import MemoryDraft

    sessions = SessionStore(service.paths)
    session = sessions.create()
    sessions.append(
        session, {"type": "message", "role": "user", "id": "m1", "content": "早饭吃面包"}
    )
    created = service.memorize(
        MemoryDraft(topic="food", text="早饭吃面包"), session_id=session.id, message_id="m1"
    )
    # 即使中间记了其他条目，本会话内仍可随时原地修订更早的那条。
    other = service.memorize(
        MemoryDraft(topic="drinks", text="午后喝乌龙茶"), session_id=session.id, message_id="m1"
    )
    sessions.append(
        session, {"type": "message", "role": "user", "id": "m2", "content": "还配黑咖啡"}
    )

    guard = RecallContext(service, session_id=session.id)
    guard.seed_session_memories(session.id, service.session_entries(session.id))
    guard.begin_model_request()
    tools = build_tools(service, session, config=service.config, evidence=guard)

    # 同会话已展示且版本未变：一步直接原地 UPDATE，不触发多余 review_required。
    updated = call(
        tools,
        "correct",
        memory_id=created.id,
        text="早饭吃面包配黑咖啡",
        expected_revision=created.revision,
    )
    assert "memory" in updated
    assert updated["memory"]["id"] == created.id
    assert updated["memory"]["text"] == "早饭吃面包配黑咖啡"
    assert updated["memory"]["revision"] > created.revision
    assert updated["previous"]["id"] == created.id
    assert updated["previous"]["text"] == "早饭吃面包"
    assert updated["previous"]["revision"] == created.revision
    # 不保留中间草稿快照：memory_versions 仅保留最新 1 行。
    history = service.store.version_history(created.id)
    assert [row["text"] for row in history] == ["早饭吃面包配黑咖啡"]
    assert {e.id for e in service.store.entries()} == {created.id, other.id}

    # 若期间被外部手动改过，版本不再匹配，则自动退回 review_required 保护并发写入。
    service.correct(created.id, MemoryDraft(topic="food", text="人工改过的版本"))
    guard.begin_model_request()
    stale = call(tools, "correct", memory_id=created.id, text="模型基于旧版本的修订")
    assert stale["status"] == "review_required"


def test_cross_session_correct_creates_superseding_entry_and_deprecates_original(service):
    from syvrio.backend.modules.memory import MemoryDraft

    sessions = SessionStore(service.paths)
    first = sessions.create()
    sessions.append(
        first, {"type": "message", "role": "user", "id": "m-old", "content": "旧会话陈述"}
    )
    old = service.memorize(
        MemoryDraft(topic="food", text="早饭喝牛奶"), session_id=first.id, message_id="m-old"
    )

    second = sessions.create()
    sessions.append(
        second, {"type": "message", "role": "user", "id": "m-new", "content": "其实改喝咖啡了"}
    )
    guard = RecallContext(service, session_id=second.id)
    guard.begin_model_request()
    tools = build_tools(service, second, config=service.config, evidence=guard)

    review = call(tools, "correct", memory_id=old.id, text="早饭喝黑咖啡")
    assert review["status"] == "review_required"
    guard.begin_model_request()
    replaced = call(tools, "correct", memory_id=old.id, text="早饭喝黑咖啡")

    new_mem = replaced["memory"]
    assert new_mem["id"] != old.id
    assert new_mem["text"] == "早饭喝黑咖啡"
    assert replaced["previous"]["id"] == old.id
    assert replaced["previous"]["text"] == "早饭喝牛奶"
    assert replaced["previous"]["status"] == "active"
    saved_new = service.store.find(new_mem["id"])
    saved_old = service.store.find(old.id)
    assert saved_new.supersedes == old.id
    assert saved_new.source_session_id == second.id
    assert saved_old.status == "deprecated"
    assert saved_old.text == "早饭喝牛奶"
    assert saved_old.source_session_id == first.id


def test_transition_and_deprecate_return_previous_snapshot(service):
    from syvrio.backend.modules.memory import MemoryDraft

    sessions = SessionStore(service.paths)
    first = sessions.create()
    sessions.append(first, {"type": "message", "role": "user", "id": "m1", "content": "住在杭州"})
    old = service.memorize(
        MemoryDraft(topic="life", text="目前住在杭州"), session_id=first.id, message_id="m1"
    )

    second = sessions.create()
    sessions.append(
        second, {"type": "message", "role": "user", "id": "m2", "content": "搬到上海了"}
    )
    guard = RecallContext(service, session_id=second.id)
    guard.begin_model_request()
    tools = build_tools(service, second, config=service.config, evidence=guard)

    assert (
        call(tools, "transition", memory_id=old.id, topic="life", text="目前住在上海")["status"]
        == "review_required"
    )
    guard.begin_model_request()
    moved = call(tools, "transition", memory_id=old.id, topic="life", text="目前住在上海")
    assert moved["memory"]["text"] == "目前住在上海"
    assert moved["previous"]["id"] == old.id
    assert moved["previous"]["text"] == "目前住在杭州"

    new_id = moved["memory"]["id"]
    guard.begin_model_request()
    assert call(tools, "deprecate", memory_id=new_id)["status"] == "review_required"
    guard.begin_model_request()
    deprecated = call(tools, "deprecate", memory_id=new_id)
    assert deprecated["memory"]["status"] == "deprecated"
    assert deprecated["previous"]["id"] == new_id
    assert deprecated["previous"]["status"] == "active"
    assert deprecated["previous"]["text"] == "目前住在上海"


def test_review_required_caps_pending_items_and_prioritizes_relevant(service, chat):
    from syvrio.backend.modules.chat.service.evidence import MAX_REVIEW_PENDING
    from syvrio.backend.modules.memory import MemoryDraft

    _, tools = chat
    for idx in range(MAX_REVIEW_PENDING + 15):
        service.create_pending(
            MemoryDraft(topic="misc", text=f"合成无关待审条目 {idx}"),
            "需要确认吗？",
            [],
        )
    relevant = service.create_pending(
        MemoryDraft(topic="drinks", text="合成观测站偏好手冲咖啡"),
        "是否长期保留？",
        [],
    )

    review = call(tools, "memorize", topic="drinks", text="合成观测站每天喝手冲咖啡")
    assert review["status"] == "review_required"
    assert len(review["pending"]) == MAX_REVIEW_PENDING
    assert review["pending_total"] == MAX_REVIEW_PENDING + 16
    assert relevant.id in {item["id"] for item in review["pending"]}
