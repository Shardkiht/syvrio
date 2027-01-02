"""重试消息多版本切换、DDL 平滑升级迁移与永久删除清理队列测试。"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from syvrio.backend.composition.entry import create_api_channel as WebBackend
from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.config import ChatConfig, Config, LLMConfig, RetrievalConfig
from syvrio.backend.infra.llm import ChatModelError, GenerationCancelled
from syvrio.backend.infra.llm.models import AssistantTurn, ToolCall
from syvrio.backend.infra.persistence.database import (
    _RETRY_ATTEMPTS_MIGRATED_KEY,
    APPLICATION_ID,
    database_path,
    encode,
    transaction,
)
from syvrio.backend.infra.persistence.session_indexes import index_message
from syvrio.backend.infra.persistence.settings import read_setting, write_setting
from syvrio.backend.modules.chat.conversation import QUEUE_SETTING_KEY
from syvrio.backend.modules.memory import MemoryService
from syvrio.backend.modules.sessions import Session
from syvrio.backend.modules.sessions.repo.store import SessionStore
from tests.support.proposals import decision_turn
from tests.support.resident_api import create_app

pytestmark = pytest.mark.web

BASE_URL = "http://127.0.0.1:8746"


def _make_legacy_db(tmp_path: Path) -> SyvrioPaths:
    """构造升级前的 SQLite 主库：移除 turn_root/attempt_id 列、events_by_turn 索引和迁移标记。"""
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime")
    paths.vault_dir.mkdir(parents=True, exist_ok=True)
    paths.runtime_dir.mkdir(parents=True, exist_ok=True)
    # 先用当前结构建空库，再重建旧版 session_events 结构并删掉迁移标记。
    with transaction(paths):
        pass
    db_file = database_path(paths)
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("DROP INDEX IF EXISTS events_by_turn")
        conn.execute("DROP INDEX IF EXISTS events_by_session")
        conn.execute("DROP INDEX IF EXISTS pending_users")
        conn.execute("DROP INDEX IF EXISTS visible_history")
        conn.execute("DROP INDEX IF EXISTS latest_summary")
        conn.execute("DROP TRIGGER IF EXISTS reasoning_changed")
        conn.execute("DROP TRIGGER IF EXISTS tool_preview_insert")
        conn.execute("DROP TRIGGER IF EXISTS tool_content_changed")
        conn.execute("DROP TRIGGER IF EXISTS search_insert")
        conn.execute("DROP TRIGGER IF EXISTS search_delete")
        conn.execute("DROP TRIGGER IF EXISTS search_update")
        conn.execute("ALTER TABLE session_events RENAME TO session_events_new")
        conn.execute("""CREATE TABLE session_events (
            seq INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
            message_id TEXT,
            role TEXT,
            at TEXT NOT NULL,
            distilled INTEGER NOT NULL DEFAULT 0,
            tool_length INTEGER,
            tool_preview TEXT,
            payload TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(payload)),
            reasoning TEXT CHECK(reasoning IS NULL OR json_valid(reasoning)),
            content TEXT,
            UNIQUE(session_id, message_id)
        )""")
        conn.execute("DROP TABLE session_events_new")
        conn.execute("CREATE INDEX events_by_session ON session_events(session_id,seq)")
        conn.execute("""CREATE INDEX pending_users ON session_events(session_id,seq)
            WHERE active=1 AND kind='message' AND role='user' AND distilled=0""")
        conn.execute("""CREATE INDEX visible_history ON session_events(session_id,seq)
            WHERE active=1 AND kind IN ('message','assistant','tool','summary','turn_failed')""")
        conn.execute(
            "CREATE INDEX latest_summary ON session_events(session_id,seq) WHERE active=1 AND kind='summary'"
        )
        conn.execute("""CREATE TRIGGER reasoning_changed AFTER UPDATE OF reasoning ON session_events
            WHEN new.reasoning IS NOT old.reasoning BEGIN
                UPDATE sessions SET revision=revision+1,history_revision=history_revision+1 WHERE id=new.session_id;
            END""")
        insert_new = """INSERT INTO search_signatures(started_at,session_id,event_id)
            SELECT started_at,new.session_id,new.seq FROM sessions
            WHERE id=new.session_id AND new.kind IN ('message','assistant') AND new.content IS NOT NULL;"""
        delete_old = "DELETE FROM search_signatures WHERE event_id=old.seq;"
        conn.execute(
            f"CREATE TRIGGER search_insert AFTER INSERT ON session_events BEGIN {insert_new} END"
        )
        conn.execute(
            f"CREATE TRIGGER search_delete AFTER DELETE ON session_events BEGIN {delete_old} END"
        )
        conn.execute(
            f"""CREATE TRIGGER search_update AFTER UPDATE OF content,kind,session_id,seq
                ON session_events BEGIN {delete_old} {insert_new} END"""
        )
        conn.execute("DELETE FROM settings WHERE key=?", (_RETRY_ATTEMPTS_MIGRATED_KEY,))
        conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
        conn.commit()
    finally:
        conn.close()
    return paths


def _insert_legacy_event(
    conn: sqlite3.Connection,
    seq: int,
    session_id: str,
    kind: str,
    *,
    active: int = 1,
    message_id: str | None = None,
    role: str | None = None,
    at: str = "2026-12-01T10:00:00Z",
    distilled: int = 0,
    content: str | None = None,
    payload: dict | None = None,
) -> None:
    conn.execute(
        """INSERT INTO session_events(seq,session_id,kind,active,message_id,role,at,distilled,content,payload)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            seq,
            session_id,
            kind,
            active,
            message_id,
            role,
            at,
            distilled,
            content,
            encode(payload or {}),
        ),
    )
    if kind in {"message", "assistant"} and content is not None:
        index_message(conn, seq, content)


def _new_png_bytes(color: tuple[int, int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color).save(buf, format="PNG")
    return buf.getvalue()


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_type = ""
        data = ""
        for line in block.splitlines():
            if line.startswith("event: "):
                event_type = line[7:].strip()
            elif line.startswith("data: "):
                data = line[6:].strip()
        if event_type:
            events.append((event_type, json.loads(data) if data else {}))
    return events


def _wait_turn_done(client: TestClient, headers: dict, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        q = client.get("/api/chat/queue", headers=headers).json()
        if q["active"] is None:
            return q
        time.sleep(0.02)
    raise AssertionError("Turn did not finish in time")


def _make_app_client(tmp_path: Path, model) -> tuple[MemoryService, object, TestClient, dict]:
    cfg = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(provider="openai", model="fake-model"),
        chat=ChatConfig(context_window=32000),
        retrieval=RetrievalConfig(method="keyword"),
    )
    service = MemoryService(cfg)
    service.initialize_files()
    backend = WebBackend(service=service)
    backend._runtime.model = model
    app = create_app(backend, autostart=True)
    client = TestClient(app, base_url=BASE_URL)
    headers = {"X-Syvrio-View": uuid4().hex}
    return service, backend, client, headers


class _ScriptedModel:
    """按脚本返回模型响应并记录收到的 messages。"""

    def __init__(self, steps: list):
        self._steps = list(steps)
        self.calls: list[list[dict]] = []

    def chat(self, messages, tools, on_delta=None, **_kwargs):
        self.calls.append([dict(m) for m in messages])
        action = self._steps.pop(0)
        if callable(action):
            try:
                return action(messages, tools, on_delta)
            except TypeError:
                return action(messages)
        if isinstance(action, Exception):
            raise action
        if on_delta is not None and action.content:
            on_delta(action.content)
        return action


def test_legacy_db_upgrades_schema_and_migrates_retry_chains_losslessly(tmp_path):
    paths = _make_legacy_db(tmp_path)
    conn = sqlite3.connect(database_path(paths))
    try:
        # 三个会话：s1 含同原文三连重试链 + 穿插控制事件 + distilled + 附件 + summary + 普通后续轮；
        # s2 含编辑重发（不同正文/附件）；s3 含彻底 undo 的链、含 summary 打断的链、含记忆引用的旧消息。
        for sid in ("s-chain", "s-edit", "s-keep"):
            conn.execute(
                """INSERT INTO sessions(id,started_at,updated_at,last_message_at,messages,undistilled,tokens)
                   VALUES(?,?,?,?,?,?,?)""",
                (
                    sid,
                    "2026-12-01T10:00:00Z",
                    "2026-12-01T10:05:00Z",
                    "2026-12-01T10:05:00Z",
                    1,
                    1,
                    10,
                ),
            )

        # s-chain: U1/A1 -> closed -> distilled(up_to=U1) -> undo(U1) -> U2/A2 -> title -> undo(U2) -> U3/A3 -> summary(covered=12) -> U4/A4
        _insert_legacy_event(
            conn,
            1,
            "s-chain",
            "meta",
            message_id="s-chain",
            payload={"started_at": "2026-12-01T10:00:00Z"},
        )
        _insert_legacy_event(
            conn,
            2,
            "s-chain",
            "message",
            active=0,
            message_id="u1",
            role="user",
            distilled=1,
            content="same question",
        )
        _insert_legacy_event(
            conn, 3, "s-chain", "assistant", active=0, message_id="a1", content="draft answer one"
        )
        _insert_legacy_event(conn, 4, "s-chain", "closed", active=1, content=None)
        _insert_legacy_event(conn, 5, "s-chain", "distilled", active=1, payload={"up_to": "u1"})
        _insert_legacy_event(
            conn, 6, "s-chain", "undo", active=1, message_id="undo1", payload={"message_id": "u1"}
        )
        _insert_legacy_event(
            conn,
            7,
            "s-chain",
            "message",
            active=0,
            message_id="u2",
            role="user",
            distilled=0,
            content="same question",
        )
        _insert_legacy_event(
            conn, 8, "s-chain", "assistant", active=0, message_id="a2", content="draft answer two"
        )
        _insert_legacy_event(
            conn, 9, "s-chain", "title", active=1, payload={"title": "Chain Title"}
        )
        _insert_legacy_event(
            conn, 10, "s-chain", "undo", active=1, message_id="undo2", payload={"message_id": "u2"}
        )
        _insert_legacy_event(
            conn,
            11,
            "s-chain",
            "message",
            active=1,
            message_id="u3",
            role="user",
            distilled=0,
            content="same question",
        )
        _insert_legacy_event(
            conn,
            12,
            "s-chain",
            "assistant",
            active=1,
            message_id="a3",
            content="final answer three",
        )
        # 原本第 13 条（index 12）是 summary，覆盖前 12 条（seq 1..12）。
        _insert_legacy_event(
            conn,
            13,
            "s-chain",
            "summary",
            active=1,
            message_id="sum1",
            content="compressed",
            payload={"covered_records": 12, "distilled_ids": ["u1"]},
        )
        _insert_legacy_event(
            conn,
            14,
            "s-chain",
            "message",
            active=1,
            message_id="u4",
            role="user",
            content="follow up",
        )
        _insert_legacy_event(
            conn, 15, "s-chain", "assistant", active=1, message_id="a4", content="follow up reply"
        )
        # 三份相同附件副本分别挂在 u1/u2/u3 上。
        for uid in ("u1", "u2", "u3"):
            conn.execute(
                "INSERT INTO attachments(session_id,message_id,id,sha256,size,name,media_type) VALUES(?,?,?,?,?,?,?)",
                ("s-chain", uid, f"att-{uid}", "sha-same", 4, "pic.png", "image/png"),
            )

        # s-edit: 编辑改正文 + 相同正文换附件 -> 均不得并入重试链。
        _insert_legacy_event(
            conn,
            20,
            "s-edit",
            "meta",
            message_id="s-edit",
            payload={"started_at": "2026-12-01T10:00:00Z"},
        )
        _insert_legacy_event(
            conn,
            21,
            "s-edit",
            "message",
            active=0,
            message_id="e1",
            role="user",
            content="old text",
        )
        _insert_legacy_event(
            conn, 22, "s-edit", "assistant", active=0, message_id="ea1", content="old reply"
        )
        _insert_legacy_event(
            conn, 23, "s-edit", "undo", active=1, message_id="eundo1", payload={"message_id": "e1"}
        )
        _insert_legacy_event(
            conn,
            24,
            "s-edit",
            "message",
            active=1,
            message_id="e2",
            role="user",
            content="new edited text",
        )
        _insert_legacy_event(
            conn, 25, "s-edit", "assistant", active=1, message_id="ea2", content="new reply"
        )
        _insert_legacy_event(
            conn,
            26,
            "s-edit",
            "message",
            active=0,
            message_id="e3",
            role="user",
            content="same cap",
        )
        _insert_legacy_event(
            conn, 27, "s-edit", "assistant", active=0, message_id="ea3", content="cap reply 1"
        )
        _insert_legacy_event(
            conn, 28, "s-edit", "undo", active=1, message_id="eundo2", payload={"message_id": "e3"}
        )
        _insert_legacy_event(
            conn,
            29,
            "s-edit",
            "message",
            active=1,
            message_id="e4",
            role="user",
            content="same cap",
        )
        _insert_legacy_event(
            conn, 30, "s-edit", "assistant", active=1, message_id="ea4", content="cap reply 2"
        )
        conn.execute(
            "INSERT INTO attachments(session_id,message_id,id,sha256,size,name,media_type) VALUES(?,?,?,?,?,?,?)",
            ("s-edit", "e3", "att-e3", "sha-a", 4, "a.png", "image/png"),
        )
        conn.execute(
            "INSERT INTO attachments(session_id,message_id,id,sha256,size,name,media_type) VALUES(?,?,?,?,?,?,?)",
            ("s-edit", "e4", "att-e4", "sha-b", 4, "b.png", "image/png"),
        )

        # s-keep: 末尾也被 undo 的链、summary 阻断的链、有 memory 引用的旧消息。
        _insert_legacy_event(
            conn,
            40,
            "s-keep",
            "meta",
            message_id="s-keep",
            payload={"started_at": "2026-12-01T10:00:00Z"},
        )
        _insert_legacy_event(
            conn, 41, "s-keep", "message", active=0, message_id="k1", role="user", content="gone"
        )
        _insert_legacy_event(
            conn, 42, "s-keep", "undo", active=1, message_id="kundo1", payload={"message_id": "k1"}
        )
        _insert_legacy_event(
            conn, 43, "s-keep", "message", active=0, message_id="k2", role="user", content="gone"
        )
        _insert_legacy_event(
            conn, 44, "s-keep", "undo", active=1, message_id="kundo2", payload={"message_id": "k2"}
        )
        _insert_legacy_event(
            conn, 45, "s-keep", "message", active=0, message_id="ks1", role="user", content="split"
        )
        _insert_legacy_event(
            conn,
            46,
            "s-keep",
            "summary",
            active=0,
            message_id="ksum",
            content="mid",
            payload={"covered_records": 1, "distilled_ids": []},
        )
        _insert_legacy_event(
            conn, 47, "s-keep", "undo", active=1, message_id="kundo3", payload={"message_id": "ks1"}
        )
        _insert_legacy_event(
            conn, 48, "s-keep", "message", active=1, message_id="ks2", role="user", content="split"
        )
        _insert_legacy_event(
            conn, 49, "s-keep", "message", active=0, message_id="km1", role="user", content="cited"
        )
        _insert_legacy_event(
            conn, 50, "s-keep", "undo", active=1, message_id="kundo4", payload={"message_id": "km1"}
        )
        _insert_legacy_event(
            conn, 51, "s-keep", "message", active=1, message_id="km2", role="user", content="cited"
        )
        conn.execute(
            """INSERT INTO memories(id,topic,status,text,recorded_at,session_id,message_id,extensions,revision)
               VALUES('mem-1','general','active','keep me','2026-12-01T10:00:00Z','s-keep','km1','{}',1)"""
        )
        conn.commit()
    finally:
        conn.close()

    store = SessionStore(paths)
    # 首次打开触发平滑升级和迁移。
    with transaction(paths) as db:
        marker = db.execute(
            "SELECT value FROM settings WHERE key=?", (_RETRY_ATTEMPTS_MIGRATED_KEY,)
        ).fetchone()
        assert marker is not None and marker[0] == "1"

        chain_rows = db.execute(
            """SELECT seq, kind, active, message_id, distilled, turn_root, attempt_id, payload
               FROM session_events WHERE session_id='s-chain' ORDER BY seq ASC"""
        ).fetchall()
        # 删除了 u1, undo1, u2, undo2 共 4 行；15 - 4 = 11 行。
        assert len(chain_rows) == 11
        by_id = {r["message_id"]: r for r in chain_rows if r["message_id"]}
        assert "u1" not in by_id and "u2" not in by_id
        assert "undo1" not in by_id and "undo2" not in by_id
        # u3 保留原 message_id，排在最前槽位（seq=2），distilled=1，turn_root=u3，attempt_id=NULL。
        assert by_id["u3"]["seq"] == 2
        assert by_id["u3"]["active"] == 1
        assert by_id["u3"]["distilled"] == 1
        assert by_id["u3"]["turn_root"] == "u3"
        assert by_id["u3"]["attempt_id"] is None
        # 三次回答依次紧随其后，turn_root=u3，attempt_id 分别为 u1/u2/u3，active 分别为 0/0/1。
        assert (by_id["a1"]["turn_root"], by_id["a1"]["attempt_id"], by_id["a1"]["active"]) == (
            "u3",
            "u1",
            0,
        )
        assert (by_id["a2"]["turn_root"], by_id["a2"]["attempt_id"], by_id["a2"]["active"]) == (
            "u3",
            "u2",
            0,
        )
        assert (by_id["a3"]["turn_root"], by_id["a3"]["attempt_id"], by_id["a3"]["active"]) == (
            "u3",
            "u3",
            1,
        )
        assert by_id["a1"]["seq"] < by_id["a2"]["seq"] < by_id["a3"]["seq"] < by_id["sum1"]["seq"]
        # distilled 游标和 summary.distilled_ids 已安全改指向 u3。
        distilled_row = next(r for r in chain_rows if r["kind"] == "distilled")
        assert json.loads(distilled_row["payload"])["up_to"] == "u3"
        sum_payload = json.loads(by_id["sum1"]["payload"])
        assert sum_payload["distilled_ids"] == ["u3"]
        # summary.covered_records 校准为 8（meta, u3, a1, closed, a2, distilled, title, a3 共 8 行）。
        assert sum_payload["covered_records"] == 8
        # 普通后续回合补列完整。
        assert (by_id["u4"]["turn_root"], by_id["u4"]["attempt_id"]) == ("u4", None)
        assert (by_id["a4"]["turn_root"], by_id["a4"]["attempt_id"]) == ("u4", "u4")
        # 附件仅保留 u3 副本。
        att_mids = [
            r[0]
            for r in db.execute(
                "SELECT message_id FROM attachments WHERE session_id='s-chain'"
            ).fetchall()
        ]
        assert att_mids == ["u3"]
        # search_signatures 均已刷新为 ready=1。
        pending_sigs = db.execute(
            "SELECT COUNT(*) FROM search_signatures WHERE session_id='s-chain' AND ready=0"
        ).fetchone()[0]
        assert pending_sigs == 0
        # sessions.undistilled 与实际一致（仅 u4 未沉淀）。
        undistilled = db.execute("SELECT undistilled FROM sessions WHERE id='s-chain'").fetchone()[
            0
        ]
        assert undistilled == 1

        # 编辑重发未被合并。
        edit_mids = [
            r[0]
            for r in db.execute(
                "SELECT message_id FROM session_events WHERE session_id='s-edit' AND message_id IS NOT NULL ORDER BY seq"
            ).fetchall()
        ]
        assert edit_mids == [
            "s-edit",
            "e1",
            "ea1",
            "eundo1",
            "e2",
            "ea2",
            "e3",
            "ea3",
            "eundo2",
            "e4",
            "ea4",
        ]

        # 被彻底 undo / summary 阻断 / memory 引用的旧链均保持原样。
        keep_mids = [
            r[0]
            for r in db.execute(
                "SELECT message_id FROM session_events WHERE session_id='s-keep' AND message_id IS NOT NULL ORDER BY seq"
            ).fetchall()
        ]
        assert keep_mids == [
            "s-keep",
            "k1",
            "kundo1",
            "k2",
            "kundo2",
            "ks1",
            "ksum",
            "kundo3",
            "ks2",
            "km1",
            "kundo4",
            "km2",
        ]

    # context_history 校验 summary.covered_records 校准无误（仅返回 u4/a4）。
    summary_text, ctx_history, _ = store.context_history(
        "s-chain", include_reasoning=False, active_message_id=None
    )
    assert summary_text == "compressed"
    assert [r["id"] for r in ctx_history] == ["u4", "a4"]

    # 搜索只命中最终活跃版本，不返回旧草稿。
    hits = store.search_chats("final answer three")["results"]
    assert len(hits) == 1 and hits[0]["message_id"] == "a3"
    assert store.search_chats("draft answer one")["results"] == []

    # history_window 正确暴露 u3 的 3 个版本；再次打开保持幂等。
    window = store.history_window("s-chain", 50, archived=False, before_seq=None, tool_preview=300)
    assert window.attempts["u3"] == {"ids": ["u1", "u2", "u3"], "active_id": "u3"}
    with transaction(paths) as db:
        assert (
            db.execute("SELECT COUNT(*) FROM session_events WHERE session_id='s-chain'").fetchone()[
                0
            ]
            == 11
        )


def test_retry_preserves_message_attachments_restores_memory_and_switches_context(tmp_path):
    first_tool_call = AssistantTurn(
        content="",
        tool_calls=[
            ToolCall(
                id="call-1",
                name="memorize",
                arguments={"topic": "general/notes", "text": "temporary memory from v1"},
            )
        ],
    )
    model = _ScriptedModel(
        [
            first_tool_call,
            decision_turn("call-2"),
            AssistantTurn(content="answer v1"),
            AssistantTurn(content="answer v2"),
            AssistantTurn(content="answer v3"),
        ]
    )
    service, backend, client, headers = _make_app_client(tmp_path, model)
    with client:
        # 发送带图片附件的纯图片消息（文本为空，验证纯重试不触发 MESSAGE_CANNOT_BE_EMPTY）。
        img_bytes = _new_png_bytes((20, 120, 200))
        resp = client.post(
            "/api/chat/attachments",
            headers=headers,
            data={"message": ""},
            files=[("files", ("dot.png", img_bytes, "image/png"))],
        )
        assert resp.status_code == 200
        events = _parse_sse(resp.text)
        saved = next(payload for kind, payload in events if kind == "message_saved")
        sid = saved["session_id"]
        root_id = saved["message_id"]

        # v1 写入了一条记忆。
        v1_memories = [m.text for m in service.store.entries() if m.status == "active"]
        assert v1_memories == ["temporary memory from v1"]

        # 纯重试 -> v2：保留原用户消息和附件，撤回 v1 写入的记忆。
        r2 = client.post(
            "/api/chat/retry",
            headers=headers,
            json={"session_id": sid, "message_id": root_id},
        )
        assert r2.status_code == 200
        r2_events = _parse_sse(r2.text)
        r2_saved = next(payload for kind, payload in r2_events if kind == "message_saved")
        assert r2_saved["message_id"] == root_id
        assert [m.text for m in service.store.entries() if m.status == "active"] == []

        # 确认历史只有一条用户消息且附件完好，助手消息带 2 个版本元数据。
        history = client.get(f"/api/sessions/{sid}", headers=headers).json()
        users = [item for item in history["items"] if item["role"] == "user"]
        assistants = [item for item in history["items"] if item["role"] == "assistant"]
        assert len(users) == 1 and users[0]["id"] == root_id and len(users[0]["attachments"]) == 1
        assert len(assistants) == 1 and assistants[0]["content"] == "answer v2"
        assert assistants[0]["attempt_count"] == 2
        assert assistants[0]["attempt_index"] == 2
        assert assistants[0]["attempt_active_index"] == 2
        aid1, aid2 = assistants[0]["attempt_ids"]

        # 切换末尾版本回 v1，刷新历史持久化一致，last_plan 已清空。
        backend._runtime.last_plan = object()
        switched = client.post(
            f"/api/sessions/{sid}/turns/{root_id}/attempt",
            headers=headers,
            json={"attempt_id": aid1},
        )
        assert switched.status_code == 200
        sw_body = switched.json()
        assert sw_body["attempt_id"] == aid1
        assert sw_body["attempt_index"] == 1
        assert sw_body["attempt_active_index"] == 1
        assert sw_body["history_version"]
        assert backend._runtime.last_plan is None
        # v1 包含工具调用 + 工具结果 + 最终回答。
        assert any(i["role"] == "tool" for i in sw_body["items"])
        assert any(
            i["role"] == "assistant" and i["content"] == "answer v1" for i in sw_body["items"]
        )

        # 发送下一轮对话，验证 context_history 与 LLM 收到的 messages 确实拼接了选中的 v1 而非 v2！
        r3 = client.post(
            "/api/chat",
            headers=headers,
            json={"session_id": sid, "message": "next turn question"},
        )
        assert r3.status_code == 200
        llm_messages_text = json.dumps(model.calls[-1], ensure_ascii=False)
        assert "answer v1" in llm_messages_text
        assert "answer v2" not in llm_messages_text
        _, ctx_records, _ = backend._sessions.context_history(
            sid, include_reasoning=False, active_message_id=None
        )
        assert any(r.get("content") == "answer v1" for r in ctx_records)
        assert not any(r.get("content") == "answer v2" for r in ctx_records)

        # 此时第一轮已成为历史中段：只读获取 v2 返回 200，写切换返回 409 edit_conflict。
        ro = client.get(f"/api/sessions/{sid}/turns/{root_id}/attempts/{aid2}", headers=headers)
        assert ro.status_code == 200
        assert ro.json()["items"][0]["content"] == "answer v2"
        assert ro.json()["attempt_active_index"] == 1

        blocked = client.post(
            f"/api/sessions/{sid}/turns/{root_id}/attempt",
            headers=headers,
            json={"attempt_id": aid2},
        )
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "edit_conflict"

        # 不存在的版本返回 404。
        missing = client.get(
            f"/api/sessions/{sid}/turns/{root_id}/attempts/no-such", headers=headers
        )
        assert missing.status_code == 404

        # 归档会话仍支持 ?archived=true 只读翻看，禁止写切换。
        # 后台标题/沉淀任务仍在运行时归档会被保护性拦截（409），等其结束后再归档。
        deadline = time.monotonic() + 10
        while True:
            archived = client.post(f"/api/sessions/{sid}/archive", headers=headers)
            if archived.status_code == 200 or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        assert archived.status_code == 200
        arch_ro = client.get(
            f"/api/sessions/{sid}/turns/{root_id}/attempts/{aid2}?archived=true", headers=headers
        )
        assert arch_ro.status_code == 200
        assert arch_ro.json()["items"][0]["content"] == "answer v2"
        arch_sw = client.post(
            f"/api/sessions/{sid}/turns/{root_id}/attempt",
            headers=headers,
            json={"attempt_id": aid2},
        )
        assert arch_sw.status_code == 409


def test_consecutive_retry_failures_and_cancel_do_not_collide(tmp_path):
    entered = threading.Event()
    release = threading.Event()

    def slow_cancel(_messages, _tools, on_delta):
        entered.set()
        release.wait(timeout=5)
        raise GenerationCancelled("Stopped by user")

    model = _ScriptedModel(
        [
            ChatModelError("boom 1", code="llm_failed"),
            ChatModelError("boom 2", code="llm_failed"),
            slow_cancel,
        ]
    )
    _, _, client, headers = _make_app_client(tmp_path, model)
    with client:
        r1 = client.post("/api/chat", headers=headers, json={"message": "flaky"})
        assert r1.status_code == 200
        e1 = _parse_sse(r1.text)
        saved = next(payload for kind, payload in e1 if kind == "message_saved")
        sid, root_id = saved["session_id"], saved["message_id"]

        # 第二次连续失败不撞 UNIQUE(session_id, message_id)。
        r2 = client.post(
            "/api/chat/retry",
            headers=headers,
            json={"session_id": sid, "message_id": root_id},
        )
        assert r2.status_code == 200
        assert any(kind == "failed" for kind, _ in _parse_sse(r2.text))

        # 第三次生成中检查 busy 拦截，随后取消并验证 interrupted 助手记录带正确 attempt_id。
        receipt = client.post(
            "/api/chat/retry?receipt=1",
            headers=headers,
            json={"session_id": sid, "message_id": root_id},
        )
        assert receipt.status_code == 202
        rc = receipt.json()
        assert rc["retry_turn_root"] == root_id and rc["message_id"] == root_id
        assert entered.wait(timeout=5)

        hist_mid = client.get(f"/api/sessions/{sid}", headers=headers).json()
        busy_sw = client.post(
            f"/api/sessions/{sid}/turns/{root_id}/attempt",
            headers=headers,
            json={"attempt_id": "any"},
        )
        assert busy_sw.status_code == 409 and busy_sw.json()["error"]["code"] == "busy"
        busy_rt = client.post(
            "/api/chat/retry",
            headers=headers,
            json={"session_id": sid, "message_id": root_id},
        )
        assert busy_rt.status_code == 409 and busy_rt.json()["error"]["code"] == "busy"
        assert hist_mid["session_id"] == sid

        cancel = client.post("/api/chat/cancel", headers=headers, json={"turn_id": rc["turn_id"]})
        assert cancel.status_code == 200 and cancel.json()["cancelled"] is True
        release.set()
        _wait_turn_done(client, headers)

        # 三个版本（failure 1, failure 2, interrupted 3）均完整可查。
        hist = client.get(f"/api/sessions/{sid}", headers=headers).json()
        assistants = [item for item in hist["items"] if item["role"] == "assistant"]
        assert len(assistants) == 1 and assistants[0]["interrupted"] is True
        assert assistants[0]["attempt_count"] == 3
        a1, a2, a3 = assistants[0]["attempt_ids"]
        assert (
            client.get(
                f"/api/sessions/{sid}/turns/{root_id}/attempts/{a1}", headers=headers
            ).json()["items"][0]["role"]
            == "error"
        )
        assert (
            client.get(
                f"/api/sessions/{sid}/turns/{root_id}/attempts/{a2}", headers=headers
            ).json()["items"][0]["role"]
            == "error"
        )
        assert (
            client.get(
                f"/api/sessions/{sid}/turns/{root_id}/attempts/{a3}", headers=headers
            ).json()["items"][0]["interrupted"]
            is True
        )


def test_permanent_delete_clears_pending_and_persisted_queue(tmp_path):
    model = _ScriptedModel([])
    service, backend, client, headers = _make_app_client(tmp_path, model)
    with client:
        s_del = backend._sessions.create().id
        s_keep = backend._sessions.create().id
        write_setting(
            service.paths,
            QUEUE_SETTING_KEY,
            {s_del: ["queued doomed"], s_keep: ["queued survivor"]},
        )
        backend.directory.load_persisted_queues()
        assert s_del in backend.directory._pending_queues
        blocked = client.post(f"/api/sessions/{s_del}/archive", headers=headers)
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "session_protected"
        assert s_del in backend.directory._pending_queues
        assert read_setting(service.paths, QUEUE_SETTING_KEY) == {
            s_del: ["queued doomed"],
            s_keep: ["queued survivor"],
        }
        backend.directory.clear_pending_queue(s_del)
        assert client.post(f"/api/sessions/{s_del}/archive", headers=headers).status_code == 200
        # 模拟重启或残留场景下删除前仍存在内存和持久化队列项。
        backend.directory._pending_queues[s_del] = ["stale queued"]
        write_setting(
            service.paths,
            QUEUE_SETTING_KEY,
            {s_del: ["stale queued"], s_keep: ["queued survivor"]},
        )
        preview = client.get(f"/api/sessions/{s_del}/deletion-preview", headers=headers).json()
        deleted = client.delete(
            f"/api/sessions/{s_del}",
            headers=headers,
            params={
                "permanent": "true",
                "confirmed": "true",
                "pending_revision": preview["revision"],
            },
        )
        assert deleted.status_code == 200
        assert s_del not in backend.directory._pending_queues
        assert read_setting(service.paths, QUEUE_SETTING_KEY) == {s_keep: ["queued survivor"]}


def test_retry_with_inserted_message_preserves_both_inputs(tmp_path):
    model = _ScriptedModel(
        [
            AssistantTurn(content="combo v1"),
            AssistantTurn(content="combo v2"),
        ]
    )
    service, backend, client, headers = _make_app_client(tmp_path, model)
    with client:
        batch = client.post(
            "/api/chat/batch",
            headers=headers,
            json={
                "items": [
                    {"message": "first part", "submission_id": uuid4().hex},
                    {"message": "second part", "submission_id": uuid4().hex},
                ]
            },
        )
        assert batch.status_code == 202
        sid = batch.json()["session_id"]
        _wait_turn_done(client, headers)

        hist_before = client.get(f"/api/sessions/{sid}", headers=headers).json()
        users_before = [i for i in hist_before["items"] if i["role"] == "user"]
        assert [u["content"] for u in users_before] == ["first part", "second part"]
        root_id, extra_id = users_before[0]["id"], users_before[1]["id"]

        # 使用同轮插话消息 ID 触发重试，仍保留两条原消息并归入同一 root。
        r2 = client.post(
            "/api/chat/retry",
            headers=headers,
            json={"session_id": sid, "message_id": extra_id},
        )
        assert r2.status_code == 200
        llm_text = json.dumps(model.calls[-1], ensure_ascii=False)
        assert "first part" in llm_text and "second part" in llm_text

        # 重新构造后端读取，验证持久化一致。
        fresh_store = SessionStore(service.paths)
        window = fresh_store.history_window(
            sid, 50, archived=False, before_seq=None, tool_preview=300
        )
        users_after = [r for r in window.records if r["type"] == "message"]
        assert [u["id"] for u in users_after] == [root_id, extra_id]
        assert len(window.attempts[root_id]["ids"]) == 2
        assert backend._sessions.exists(sid)


def test_switching_back_to_reverted_memory_attempt_allows_undo_retry_and_tool_detail(tmp_path):
    first_tool_call = AssistantTurn(
        content="",
        tool_calls=[
            ToolCall(
                id="call-1",
                name="memorize",
                arguments={"topic": "general/notes", "text": "reverted memory from v1"},
            )
        ],
    )
    model = _ScriptedModel(
        [
            first_tool_call,
            decision_turn("call-2"),
            AssistantTurn(content="v1 with tool"),
            AssistantTurn(content="v2 plain"),
            AssistantTurn(content="v3 plain"),
        ]
    )
    service, _, client, headers = _make_app_client(tmp_path, model)
    with client:
        r1 = client.post("/api/chat", headers=headers, json={"message": "remember this"})
        assert r1.status_code == 200
        saved = next(p for k, p in _parse_sse(r1.text) if k == "message_saved")
        sid, root_id = saved["session_id"], saved["message_id"]

        h1 = client.get(f"/api/sessions/{sid}", headers=headers).json()
        tool_items = [i for i in h1["items"] if i["role"] == "tool"]
        tool_id = tool_items[-1]["id"]

        # 重试生成 v2（撤回 v1 写入的记忆），此时 v1 为非激活旧版本。
        r2 = client.post(
            "/api/chat/retry",
            headers=headers,
            json={"session_id": sid, "message_id": root_id},
        )
        assert r2.status_code == 200
        assert [m.text for m in service.store.entries() if m.status == "active"] == []

        # 非激活旧版本 v1 中的工具详情依然可读取（供翻看历史版本展开工具输出）。
        detail = client.get(f"/api/sessions/{sid}/tools/{tool_id}", headers=headers)
        assert detail.status_code == 200 and detail.json()["content"]

        h2 = client.get(f"/api/sessions/{sid}", headers=headers).json()
        aid1 = next(i for i in h2["items"] if i["role"] == "assistant")["attempt_ids"][0]

        # 切回曾经写过记忆的 v1，再点重试生成 v3 不应被缺少撤销记录锁死。
        sw = client.post(
            f"/api/sessions/{sid}/turns/{root_id}/attempt",
            headers=headers,
            json={"attempt_id": aid1},
        )
        assert sw.status_code == 200
        r3 = client.post(
            "/api/chat/retry",
            headers=headers,
            json={"session_id": sid, "message_id": root_id},
        )
        assert r3.status_code == 200
        assert any(k == "done" for k, _ in _parse_sse(r3.text))

        # 再次切回 v1 后执行 /undo 撤回整轮，应成功撤回且工具详情变为 404。
        assert (
            client.post(
                f"/api/sessions/{sid}/turns/{root_id}/attempt",
                headers=headers,
                json={"attempt_id": aid1},
            ).status_code
            == 200
        )
        undo = client.post(
            "/api/commands",
            headers=headers,
            json={"line": "/undo", "confirmed": True, "session_id": sid, "message_id": root_id},
        )
        assert undo.status_code == 200 and undo.json()["status"] == "ok"
        assert (
            client.get(
                f"/api/sessions/{sid}/turns/{root_id}/attempts/{aid1}", headers=headers
            ).status_code
            == 404
        )
        gone = client.get(f"/api/sessions/{sid}/tools/{tool_id}", headers=headers)
        assert gone.status_code == 404


def test_retry_rejects_corrupt_attachment_before_restoring_journal(tmp_path):
    model = _ScriptedModel(
        [
            AssistantTurn(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call-1",
                        name="memorize",
                        arguments={"topic": "general/notes", "text": "keep memory from v1"},
                    )
                ],
            ),
            decision_turn("call-2"),
            AssistantTurn(content="answer v1"),
        ]
    )
    service, backend, client, headers = _make_app_client(tmp_path, model)
    with client:
        img_bytes = _new_png_bytes((20, 120, 200))
        resp = client.post(
            "/api/chat/attachments",
            headers=headers,
            data={"message": "what is this"},
            files=[("files", ("dot.png", img_bytes, "image/png"))],
        )
        assert resp.status_code == 200
        saved = next(payload for kind, payload in _parse_sse(resp.text) if kind == "message_saved")
        sid, root_id = saved["session_id"], saved["message_id"]
        assert [m.text for m in service.store.entries() if m.status == "active"] == [
            "keep memory from v1"
        ]

        inputs = backend._sessions.latest_turn_inputs(sid)
        sha = inputs[0]["attachments"][0]["sha256"]
        (service.paths.attachments_dir / "objects" / sha[:2] / sha).unlink()

        retry = client.post(
            "/api/chat/retry",
            headers=headers,
            json={"session_id": sid, "message_id": root_id},
        )
        assert retry.status_code == 200
        assert any(kind == "failed" for kind, _ in _parse_sse(retry.text))

        history = client.get(f"/api/sessions/{sid}", headers=headers).json()
        assistants = [item for item in history["items"] if item["role"] == "assistant"]
        assert any(item["content"] == "answer v1" for item in assistants)
        # 附件校验失败发生在 journal.restore 与 select_attempt 之前。
        assert [m.text for m in service.store.entries() if m.status == "active"] == [
            "keep memory from v1"
        ]
        with transaction(service.paths) as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM session_events WHERE session_id=? AND kind='select_attempt'",
                    (sid,),
                ).fetchone()[0]
                == 0
            )


@pytest.mark.parametrize("mode", ["cancel", "turn_failed_oserror"])
def test_empty_retry_restores_previous_active_attempt(tmp_path, monkeypatch, mode):
    from syvrio.backend.modules.chat.service.turn_undo import prepare_retry_turn

    model = _ScriptedModel(
        [
            AssistantTurn(content="answer v1"),
            ChatModelError("boom", code="llm_failed"),
        ]
    )
    service, backend, client, headers = _make_app_client(tmp_path, model)
    with client:
        r1 = client.post("/api/chat", headers=headers, json={"message": "retry me"})
        assert r1.status_code == 200
        saved = next(payload for kind, payload in _parse_sse(r1.text) if kind == "message_saved")
        sid, root_id = saved["session_id"], saved["message_id"]

        if mode == "turn_failed_oserror":
            original_append = backend._sessions.append

            def failing_append(session, record):
                if record.get("type") == "turn_failed":
                    raise OSError("disk full")
                return original_append(session, record)

            monkeypatch.setattr(backend._sessions, "append", failing_append)
        else:
            original_ask = backend._runtime.ask

            def cancelling_ask(text, **kwargs):
                retry_root = kwargs.get("retry_turn_root")
                if retry_root is None:
                    return original_ask(text, **kwargs)
                session = kwargs.get("session") or backend._runtime.ensure_session()
                if kwargs.get("on_session") is not None:
                    kwargs["on_session"](session)
                inputs = session.latest_turn_inputs()
                prepare_retry_turn(
                    backend._runtime.service,
                    backend._runtime.sessions,
                    session,
                    str(retry_root),
                    kwargs["attempt_id"],
                )
                if kwargs.get("on_user_message") is not None:
                    kwargs["on_user_message"](str(inputs[0]["id"]))
                raise GenerationCancelled("Stopped by user")

            monkeypatch.setattr(backend._runtime, "ask", cancelling_ask)

        r2 = client.post(
            "/api/chat/retry",
            headers=headers,
            json={"session_id": sid, "message_id": root_id},
        )
        assert r2.status_code == 200
        history = client.get(f"/api/sessions/{sid}", headers=headers).json()
        assistants = [item for item in history["items"] if item["role"] == "assistant"]
        assert len(assistants) == 1 and assistants[0]["content"] == "answer v1"

        with transaction(service.paths) as db:
            rows = db.execute(
                "SELECT active, attempt_id FROM session_events "
                "WHERE session_id=? AND kind='assistant'",
                (sid,),
            ).fetchall()
            assert len(rows) == 1 and rows[0]["active"] == 1
            v1_attempt = rows[0]["attempt_id"]
            selections = [
                row["attempt_id"]
                for row in db.execute(
                    "SELECT attempt_id FROM session_events "
                    "WHERE session_id=? AND kind='select_attempt' ORDER BY seq",
                    (sid,),
                )
            ]
            assert len(selections) == 2
            assert selections[0] != v1_attempt
            assert selections[-1] == v1_attempt


def test_select_attempt_reactivates_all_inactive_single_version(tmp_path):
    service, backend, client, headers = _make_app_client(tmp_path, _ScriptedModel([]))
    with client:
        store = backend._sessions
        session = store.create()
        sid = session.id
        store.append(session, {"type": "message", "id": "u1", "role": "user", "content": "q"})
        store.append(
            session,
            {
                "type": "assistant",
                "id": "a1",
                "turn_root": "u1",
                "attempt_id": "v1",
                "content": "one",
            },
        )
        with transaction(service.paths) as db:
            db.execute(
                "UPDATE session_events SET active=0 WHERE session_id=? AND kind='assistant'",
                (sid,),
            )
        records, meta = store.read_attempt(sid, "u1", "v1")
        assert [record.get("id") for record in records] == ["a1"]
        assert meta["active_id"] == "v1" and meta["active_index"] == 1

        selected = store.select_attempt(sid, "u1", "v1")
        assert selected["active_id"] == "v1"
        window = store.history_window(sid, 20, archived=False, before_seq=None, tool_preview=300)
        assert [r["id"] for r in window.records if r.get("type") == "assistant"] == ["a1"]
        with transaction(service.paths) as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM session_events "
                    "WHERE session_id=? AND kind='select_attempt'",
                    (sid,),
                ).fetchone()[0]
                == 1
            )
            assert (
                db.execute(
                    "SELECT active FROM session_events WHERE session_id=? AND kind='assistant'",
                    (sid,),
                ).fetchone()[0]
                == 1
            )


def test_active_records_preserves_record_order_across_attempt_switches():
    session = Session(
        id="s-order",
        started_at="2026-12-01T10:00:00Z",
        records=[
            {"type": "message", "id": "u1", "role": "user", "content": "root"},
            {
                "type": "assistant",
                "id": "a1a",
                "turn_root": "u1",
                "attempt_id": "v1",
                "content": "part a",
            },
            {"type": "tool", "id": "t1", "turn_root": "u1", "attempt_id": "v1", "content": "t"},
            {
                "type": "message",
                "id": "u1-extra",
                "turn_root": "u1",
                "role": "user",
                "content": "extra",
            },
            {
                "type": "assistant",
                "id": "a1b",
                "turn_root": "u1",
                "attempt_id": "v1",
                "content": "part b",
            },
            {"type": "select_attempt", "turn_root": "u1", "attempt_id": "v2"},
            {
                "type": "assistant",
                "id": "a2",
                "turn_root": "u1",
                "attempt_id": "v2",
                "content": "v2",
            },
            {"type": "select_attempt", "turn_root": "u1", "attempt_id": "v1"},
        ],
    )
    assert [record["id"] for record in session.active_records()] == [
        "u1",
        "a1a",
        "t1",
        "u1-extra",
        "a1b",
    ]
