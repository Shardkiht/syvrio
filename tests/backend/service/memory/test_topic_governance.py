"""Topic 治理：描述字段自动迁移、改名/改分类（含空分类）、合并、标题匹配与模型目录注入。"""

from __future__ import annotations

import json
import sqlite3
from threading import Event

import pytest

from syvrio.backend.infra.config import Config
from syvrio.backend.infra.llm.models import AssistantTurn, ToolCall
from syvrio.backend.infra.persistence import evidence_versions
from syvrio.backend.infra.persistence.database import database_path, transaction
from syvrio.backend.modules.agent import AgentRuntime
from syvrio.backend.modules.memory import MemoryCorrection, MemoryDraft, MemoryService
from syvrio.backend.modules.memory.background import distillation
from syvrio.backend.modules.memory.prompts import DISTILL_PROMPT, IMPORT_PROMPT, SYSTEM_PROMPT
from syvrio.backend.modules.sessions.repo.store import SessionStore
from syvrio.backend.shared.paths import SyvrioPaths

pytestmark = pytest.mark.memory


def test_ensure_topic_description_column_upgrades_legacy_database(tmp_path):
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime")
    with transaction(paths):
        pass
    with sqlite3.connect(database_path(paths), isolation_level=None) as db:
        db.execute("ALTER TABLE topics DROP COLUMN description")
    with transaction(paths, write=False) as db:
        columns = {
            row["name"] for row in db.execute("SELECT name FROM pragma_table_info('topics')")
        }
        assert "description" in columns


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
