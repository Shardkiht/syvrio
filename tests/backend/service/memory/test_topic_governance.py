"""Topic 治理：改名/改分类（含空分类）、合并、标题匹配与模型目录注入。"""

from __future__ import annotations

import json
from threading import Event

import pytest

from syvrio.backend.infra.config import Config
from syvrio.backend.infra.llm.models import AssistantTurn, ToolCall
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.modules.chat import AgentRuntime
from syvrio.backend.modules.memory import (
    IMPORT_PROMPT,
    Dream,
    MemoryCorrection,
    MemoryDraft,
    MemoryService,
)
from syvrio.backend.modules.memory.background import distillation, dream
from syvrio.backend.modules.memory.prompts import DISTILL_PROMPT, SYSTEM_PROMPT
from syvrio.backend.modules.memory.repo import evidence_versions
from syvrio.backend.modules.sessions.repo.store import SessionStore

pytestmark = pytest.mark.memory


def test_update_topic_title_description_and_category_including_empty(tmp_path):
    service = MemoryService(Config(vault=tmp_path / "vault"))
    entry = service.note("喜欢轻量即时游戏", topic="entertainment/games")
    pending = service.create_pending(
        MemoryDraft(text="偶尔玩 Steam 独立游戏", topic="entertainment/games"),
        "是否加入游戏偏好？",
        [entry.id],
    )

    # 1. 仅更新标题与收录说明（不改路径）
    updated = service.update_topic(
        "entertainment/games",
        title="游戏与娱乐",
        description="游戏偏好、游玩进度、主机与 Steam 平台记录",
    )
    assert updated["topic"] == "entertainment/games"
    assert updated["title"] == "游戏与娱乐"
    assert updated["description"] == "游戏偏好、游玩进度、主机与 Steam 平台记录"

    # 按中文 title 解析也能自动命中原 topic，不再新建重复 topic。
    assert service.store.topic_name("游戏与娱乐") == "entertainment/games"

    # 2. 外层分类置空（允许无分类）
    ungrouped = service.update_topic(
        "entertainment/games",
        title="游戏与娱乐",
        description="游戏偏好、游玩进度与主机记录",
        category="",
    )
    assert ungrouped["topic"] == "games"
    assert ungrouped["entries"] == 1
    assert service.store.find(entry.id).topic == "games"
    assert service.queue.get(pending.id).topic == "games"
    # 无分类 topic 再次写入时直接命中自身，不自动套回 general/。
    second = service.note("最近在玩空洞骑士", topic="games")
    assert second.topic == "games"
    assert service.store.topic_name("游戏与娱乐") == "games"

    # 3. 改到中文外层分类（首尾斜杠自动容错）
    recategorized = service.update_topic(
        "games",
        title="游戏与娱乐",
        description="游戏偏好、游玩进度与主机记录",
        category="/娱乐/",
    )
    assert recategorized["topic"] == "娱乐/games"
    assert recategorized["entries"] == 2

    # 4. 目标路径已存在时拒绝覆盖，引导使用合并
    service.note("看书习惯", topic="娱乐/reading")
    service.note("其他阅读", topic="general/reading")
    with pytest.raises(ValueError, match="already exists"):
        service.update_topic("general/reading", title="阅读", description="", category="娱乐")


def test_merge_topic_moves_memories_and_candidates_preserving_evidence(tmp_path):
    service = MemoryService(Config(vault=tmp_path / "vault"))
    first = service.note("主游戏记录", topic="entertainment/主游戏")
    frag1 = service.note("碎片记录一", topic="games")
    frag2 = service.note("碎片记录二", topic="games")
    cand = service.create_pending(
        MemoryDraft(text="待审游戏记录", topic="games"), "确认加入？", [frag1.id]
    )

    pre_merge_commit = service.store.evidence_commit()
    result = service.merge_topic("general/games", "entertainment/主游戏")
    assert result == {
        "source": "general/games",
        "target": "entertainment/主游戏",
        "moved": 2,
    }
    topic_names = [row["topic"] for row in service.topics()]
    assert "general/games" not in topic_names
    assert "entertainment/主游戏" in topic_names
    assert len(service.topic_entries("entertainment/主游戏")) == 3
    assert service.queue.get(cand.id).topic == "entertainment/主游戏"
    # 快照与检索立即可见合并后的归属。
    assert {r.topic for r in service.store.snapshot().records} == {"entertainment/主游戏"}
    # 合并前固定的历史证据切点依然可读，不破坏进行中的后台任务。
    with transaction(service.paths, write=False) as db:
        historical_ids = {
            row["id"] for row in evidence_versions.visible_facts(db, pre_merge_commit)
        }
    assert historical_ids == {first.id, frag1.id, frag2.id}

    # 非 general 分类下的单段待审候选在合并时也应一并迁移。
    scoped = service.note("临时分类游戏", topic="misc/arcade")
    scoped_cand = service.create_pending(
        MemoryDraft(text="街机候选", topic="arcade"), "确认？", [scoped.id]
    )
    service.merge_topic("misc/arcade", "entertainment/主游戏")
    assert service.queue.get(scoped_cand.id).topic == "entertainment/主游戏"

    with pytest.raises(ValueError, match="must differ"):
        service.merge_topic("entertainment/主游戏", "entertainment/主游戏")


def test_prompts_and_tools_guide_topic_reuse_with_descriptions(tmp_path, monkeypatch):
    # 提示词不再强制要求英文 kebab-case。
    for prompt in (SYSTEM_PROMPT, IMPORT_PROMPT, DISTILL_PROMPT):
        assert "英文小写 kebab-case" not in prompt
        assert "description" in prompt or "说明" in prompt

    service = MemoryService(Config(vault=tmp_path / "vault"))
    service.note("喜欢浅烘手冲", topic="饮食/咖啡")
    service.update_topic(
        "饮食/咖啡",
        title="咖啡与饮品",
        description="咖啡豆口味、冲煮方式与饮品偏好",
    )

    # 1. AgentRuntime 注册 list_topics 且写前 review_required 证据包含 existing_topics。
    class ScriptedModel:
        def __init__(self):
            self.calls = []
            self.replies = [
                AssistantTurn(content="", tool_calls=[ToolCall("c1", "list_topics", {})]),
                AssistantTurn(
                    content="",
                    tool_calls=[
                        ToolCall(
                            "c2",
                            "memorize",
                            {"text": "喜欢埃塞俄比亚水洗豆", "topic": "饮食/咖啡"},
                        )
                    ],
                ),
                AssistantTurn(
                    content="",
                    tool_calls=[
                        ToolCall(
                            "c3",
                            "memorize",
                            {"text": "喜欢埃塞俄比亚水洗豆", "topic": "饮食/咖啡"},
                        )
                    ],
                ),
                AssistantTurn(content="已记下。"),
            ]

        def chat(self, messages, tools, **_kwargs):
            self.calls.append((messages, tools))
            return self.replies.pop(0)

    sessions = SessionStore(service.paths)
    model = ScriptedModel()
    runtime = AgentRuntime(service, model, sessions)
    runtime.start()
    runtime.ask("我喜欢埃塞俄比亚水洗豆")

    # 检查 list_topics 返回和 review_required 返回都带有 description。
    tool_messages = [
        json.loads(msg["content"]) for msg in model.calls[-1][0] if msg.get("role") == "tool"
    ]
    assert tool_messages[0]["topics"][0]["title"] == "咖啡与饮品"
    assert tool_messages[0]["topics"][0]["description"] == "咖啡豆口味、冲煮方式与饮品偏好"
    assert tool_messages[1]["status"] == "review_required"
    assert tool_messages[1]["existing_topics"][0]["description"] == "咖啡豆口味、冲煮方式与饮品偏好"

    # 2. 后台沉淀 payload 包含 existing_topics。
    captured = []

    def fake_ask(_settings, _prompt, payload, schema, **_kwargs):
        captured.append(payload)
        return schema(memories=[])

    monkeypatch.setattr(distillation, "ask", fake_ask)
    s2 = sessions.create()
    sessions.append(
        s2, {"type": "message", "id": "m-distill", "role": "user", "content": "最近喝蓝山"}
    )
    distillation.request(sessions, s2.id, "m-distill")
    from syvrio.backend.modules.memory.repo.jobs import job_key

    assert distillation.process(
        service, sessions, job_key(service.paths, "distillation", s2.id), lambda _: False, Event()
    )
    assert captured and captured[0]["existing_topics"][0]["title"] == "咖啡与饮品"
    assert captured[0]["existing_topics"][0]["description"] == "咖啡豆口味、冲煮方式与饮品偏好"

    # 3. read_topic 返回标题与收录说明。
    topic_view = service.read_topic("饮食/咖啡")
    assert topic_view["title"] == "咖啡与饮品"
    assert topic_view["description"] == "咖啡豆口味、冲煮方式与饮品偏好"


def test_cross_session_topic_only_correct_updates_in_place_preserving_source(tmp_path):
    service = MemoryService(Config(vault=tmp_path / "vault"))
    sessions = SessionStore(service.paths)
    s_origin = sessions.create()
    sessions.append(
        s_origin, {"type": "message", "id": "m-origin", "role": "user", "content": "偶尔喝手冲浅烘"}
    )
    s_later = sessions.create()
    sessions.append(
        s_later, {"type": "message", "id": "m-later", "role": "user", "content": "把那条挪到咖啡"}
    )
    service.note("主饮品条目", topic="饮食/咖啡")
    original = service.add(
        MemoryDraft(text="偶尔喝手冲浅烘", topic="general/misc"),
        session_id=s_origin.id,
        message_id="m-origin",
    )

    moved = service.correct(
        original.id,
        MemoryCorrection(topic="饮食/咖啡"),
        session_scoped=True,
        session_id=s_later.id,
        message_id="m-later",
    )
    assert moved.id == original.id
    assert moved.topic == "饮食/咖啡"
    assert moved.status == "active"
    assert moved.source_session_id == s_origin.id
    assert moved.source_message_id == "m-origin"
    assert len(service.store.entries(include_inactive=True)) == 2


@pytest.mark.parametrize("operation", ["correct", "update_topic", "merge_topic"])
def test_topic_moves_sync_versions_without_new_evidence_or_dream_work(service, operation):
    source_topic = "general/games"
    target_topic = "misc/games"
    if operation == "merge_topic":
        service.note("existing target fact", topic=target_topic)
    entry = service.note("topic move fact", topic=source_topic)
    inference, created = service.propose_inference_with_status(
        "derived from topic move fact", [entry.id], "habit"
    )
    assert created

    commit = service.store.evidence_commit()
    memory_revision = service.store.revision()
    history = service.store.version_history(entry.id)
    engine = Dream(service)
    engine.request()
    cut = engine.status()["evidence_commit"]
    assert cut == commit
    fingerprint = dream._state(service)[3]

    if operation == "correct":
        moved = service.correct(entry.id, MemoryCorrection(topic=target_topic))
    elif operation == "update_topic":
        service.update_topic(source_topic, title="Games", description="", category="misc")
        moved = service.store.find(entry.id)
    else:
        service.merge_topic(source_topic, target_topic)
        moved = service.store.find(entry.id)

    assert moved.topic == target_topic
    synced = service.store.version_history(entry.id)
    assert len(synced) == len(history)
    assert {row["topic"] for row in synced} == {target_topic}
    assert service.store.evidence_commit() == commit
    assert service.store.revision() == memory_revision

    comparison = service.store.compare_versions([(entry.id, history[-1]["commit_id"])])[0]
    assert comparison["cited"] == comparison["current"]

    again, created_again = service.propose_inference_with_status(
        "derived from topic move fact", [entry.id], "habit"
    )
    assert again.id == inference.id and not created_again
    assert dream._state(service)[3] == fingerprint

    assert engine.status()["evidence_commit"] == cut
    assert entry.id in {row.id for row in service.store.active_entries_at(cut)}


def test_session_memories_does_not_mark_topic_move_as_content_revision(service):
    from syvrio.backend.modules.memory.service.turn_undo import TurnJournal
    from syvrio.backend.modules.sessions.repo.store import SessionStore

    # 先写一条无关记忆让全局 memories.revision > 1，复现真实会话场景。
    service.note("earlier memory", topic="general/notes")
    sessions = SessionStore(service.paths)
    session = sessions.create()
    msg_id = sessions.append(session, {"type": "message", "role": "user", "content": "喜欢乌龙茶"})[
        "id"
    ]
    with TurnJournal(service.paths, session.id, "t1").capture():
        added = service.add(
            MemoryDraft(text="喜欢乌龙茶", topic="general/drinks"),
            session_id=session.id,
            message_id=msg_id,
        )
    assert added.revision > 1
    with TurnJournal(service.paths, session.id, "t2").capture():
        moved = service.correct(
            added.id,
            MemoryCorrection(topic="general/tea"),
            session_scoped=True,
            session_id=session.id,
            message_id=msg_id,
        )

    session_items = service.store.session_memory_changes(session.id)
    assert len(session_items) == 1
    assert session_items[0]["id"] == added.id
    assert session_items[0]["topic"] == "general/tea"
    assert session_items[0]["change_kind"] == "added"
    assert session_items[0]["previous"] is None

    # 工具卡片显式请求 include_topic_moves=True 时仍可回溯改前主题。
    tool_prev = service.previous_revision_snapshot(
        added.id,
        before_revision=moved.revision,
        session_id=session.id,
        current=moved.as_recall().model_dump(exclude_none=True),
        include_topic_moves=True,
    )
    assert tool_prev is not None and tool_prev["topic"] == "general/drinks"


def test_update_topic_moves_short_leaf_candidates_without_self_conflict(tmp_path):
    service = MemoryService(Config(vault=tmp_path / "vault"))
    entry = service.note("主游戏记录", topic="entertainment/games")
    pending = service.create_pending(
        MemoryDraft(text="待审游戏候选", topic="games"), "确认加入？", [entry.id]
    )
    assert service.queue.get(pending.id).topic == "games"

    updated = service.update_topic(
        "entertainment/games",
        title="游戏与娱乐",
        description="",
        category="娱乐",
    )

    assert updated["topic"] == "娱乐/games"
    assert service.queue.get(pending.id).topic == "娱乐/games"


@pytest.mark.parametrize("created_in_turn", [False, True])
def test_undo_cleans_new_topic_after_memory_restoration(tmp_path, created_in_turn):
    from syvrio.backend.modules.memory import TurnJournal

    service = MemoryService(Config(vault=tmp_path / "vault"))
    session = SessionStore(service.paths).create()
    journal = TurnJournal(service.paths, session.id, "topic-order")
    original = None if created_in_turn else service.note("原始事实", topic="general/origin")
    with journal.capture():
        if original is None:
            entry = service.note("原始事实", topic="general/origin")
        else:
            entry = service.correct(
                original.id, MemoryDraft(text="改写事实", topic="general/origin")
            )
        moved = service.correct(entry.id, MemoryDraft(text=entry.text, topic="general/topicc"))
    assert moved.topic == "general/topicc"
    assert "general/topicc" in {topic.topic for topic in service.store.topics()}

    assert journal.restore() > 0

    assert "general/topicc" not in {topic.topic for topic in service.store.topics()}
    restored = service.store.find(moved.id)
    if created_in_turn:
        assert restored is None
    else:
        assert restored is not None
        assert restored.text == original.text and restored.topic == original.topic
