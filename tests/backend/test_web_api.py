"""在独立 Vault 和模拟模型上测试网页适配器，无需联网或真实密钥。"""

from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from syvrio.backend.composition.entry import create_api_channel as WebBackend
from syvrio.backend.infra.base.http_contracts import APIError as WebError
from syvrio.backend.infra.config import (
    ChatConfig,
    Config,
    LLMConfig,
    RetrievalConfig,
    SearchConfig,
)
from syvrio.backend.infra.llm import ChatModelError, GenerationCancelled, LiteLLMChatModel
from syvrio.backend.infra.llm.models import AssistantTurn, ToolCall
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.infra.persistence.locking import LockTimeout
from syvrio.backend.modules.chat.service import turn_runner as agent_turn_runner
from syvrio.backend.modules.memory import MemoryDraft, MemoryService
from syvrio.backend.modules.memory.background import distillation as distillation
from syvrio.backend.modules.memory.repo.jobs import job_key, read_job
from tests.support.proposals import decision_turn
from tests.support.resident_api import create_app
from tests.support.storage import rows

pytestmark = pytest.mark.web

BASE_URL = "http://127.0.0.1:8746"


def test_session_page_only_checks_its_own_title_jobs(service, monkeypatch):
    service.initialize_files()
    channel = WebBackend(service=service)
    ids = []
    for i in range(3):
        session = channel._sessions.create()
        channel._sessions.append(session, user_msg(str(i)))
        channel._sessions.append(session, assistant_msg("answer"))
        channel._background.request_title(session.id)
        ids.append(session.id)
    looked_up = []
    lookup = channel._background.pending_titles

    def page_lookup(session_ids):
        looked_up.extend(session_ids)
        return lookup(session_ids)

    monkeypatch.setattr(channel._background, "pending_titles", page_lookup)
    page = channel.list_sessions(limit=1, offset=1)
    assert len(page.items) == 1 and looked_up == [page.items[0].id]
    assert page.items[0].id in ids and page.items[0].title_pending
    assert not channel.list_sessions(limit=1, archived=True).items and len(looked_up) == 1


def test_session_page_observes_title_completion(service, monkeypatch):
    from syvrio.backend.modules.memory.background import titles as titles

    service.initialize_files()
    channel = WebBackend(service=service)
    session = channel._sessions.create()
    channel._sessions.append(session, user_msg("q"))
    channel._sessions.append(session, assistant_msg("answer"))
    channel._background.request_title(session.id)
    lookup = channel._background.pending_titles
    monkeypatch.setattr(titles, "generate", lambda *_: "Finished")

    def finish_during_list(ids):
        with ThreadPoolExecutor(1) as worker:
            key = job_key(service.paths, "title", session.id)
            assert worker.submit(
                channel._background._step_job, "title", key, threading.Event()
            ).result(timeout=5)
        return lookup(ids)

    with monkeypatch.context() as context:
        context.setattr(channel._background, "pending_titles", finish_during_list)
        row = channel.list_sessions(limit=1).items[0]
    assert (row.title, row.title_pending) == ("Untitled session", True)
    refreshed = channel.list_sessions(limit=1).items[0]
    assert (refreshed.title, refreshed.title_pending) == ("Finished", False)


def test_rename_length_agrees_for_command_and_title_editor(client, backend):
    session_id = backend._sessions.create().id
    route = f"/api/sessions/{session_id}"
    assert client.post(f"{route}/switch").status_code == 200
    valid = "🌙" * 80
    assert client.put(f"{route}/title", json={"title": valid}).status_code == 204
    oversized = valid + "星"
    rejected = client.put(f"{route}/title", json={"title": oversized})
    assert rejected.status_code == 422
    result = client.post(
        "/api/commands",
        json={
            "line": f"/rename {oversized}",
            "session_id": session_id,
        },
    ).json()
    assert result["status"] == "error"
    assert result["message"] == rejected.json()["error"]["message"]
    assert client.get("/api/sessions").json()["items"][0]["title"] == valid


@pytest.mark.parametrize("upload", [False, True])
@pytest.mark.parametrize("existing_session", [False, True])
def test_concurrent_redelivery_returns_one_turn_even_if_first_receipt_was_lost(
    client, backend, upload, existing_session
):
    body = {"message": "Synthetic delivery probe", "submission_id": "ab" * 16}
    if existing_session:
        sid = backend._sessions.create().id
        assert client.post(f"/api/sessions/{sid}/switch").status_code == 200
        body["session_id"] = sid

    def post(payload, content=b"source"):
        if upload:
            return client.post(
                "/api/chat/attachments?receipt=1",
                data=payload,
                files={"files": ("note.txt", content)},
            )
        return client.post("/api/chat?receipt=1", json=payload)

    with ThreadPoolExecutor(2) as pool:
        first, retry = list(pool.map(lambda _: post(body), range(2)))
    assert first.status_code == retry.status_code == 202
    receipt = first.json()
    assert receipt["submission_id"] == retry.json()["submission_id"] == body["submission_id"]
    assert retry.json()["turn_id"] == receipt["turn_id"]
    assert client.get(f"/api/chat/turns/{receipt['turn_id']}").status_code == 200
    sid = receipt["session_id"]
    records = client.get(f"/api/sessions/{sid}").json()["items"]
    assert (
        len([row for row in records if row["role"] == "user"]) == backend._runtime.model.calls == 1
    )
    assert post({**body, "message": "A different payload"}).status_code == 409
    if upload:
        assert post(body, b"different bytes").status_code == 409
        assert not list((backend._service.paths.attachments_dir / ".incoming").iterdir())


class FakeModel(LiteLLMChatModel):
    """使用子类，让 AgentRuntime 走原生流式输出和思考处理路径。"""

    def __init__(self, turns):
        super().__init__(LLMConfig())
        self.turns = list(turns)
        self.calls = 0

    def chat(self, messages, tools, on_delta=None, cancel=None, *, on_reasoning=None):
        self.calls += 1
        turn = self.turns.pop(0) if self.turns else AssistantTurn(content="(empty)")
        if callable(turn):
            turn = turn(messages)
        if isinstance(turn, Exception):
            raise turn
        if on_reasoning and turn.reasoning_content:
            on_reasoning(turn.reasoning_content)
        if on_delta and turn.content:
            middle = max(1, len(turn.content) // 2)
            on_delta(turn.content[:middle])
            on_delta(turn.content[middle:])
        return turn


class GatedModel(FakeModel):
    def __init__(self):
        super().__init__([])
        self.entered = threading.Event()
        self.release = threading.Event()

    def chat(self, messages, tools, on_delta=None, cancel=None, *, on_reasoning=None):
        self.entered.set()
        if on_delta:
            on_delta("partial ")
        assert self.release.wait(timeout=10), "test model was never released"
        if cancel is not None and cancel.is_set():
            raise GenerationCancelled("Stopped by user")
        return AssistantTurn(content="partial done")


class RecallOnceModel(FakeModel):
    """首轮触发指定工具调用并可选阻塞，次轮记录收到的历史并返回完成。"""

    def __init__(self, tool_calls=None, *, gate=False):
        super().__init__([])
        self.tool_calls = tool_calls or [ToolCall("call-1", "recall", {"query": "sample"})]
        self.entered = threading.Event() if gate else None
        self.release = threading.Event() if gate else None
        self.followup = []

    def chat(self, messages, tools, on_delta=None, cancel=None, *, on_reasoning=None):
        self.calls += 1
        if self.calls == 1:
            if self.entered is not None:
                self.entered.set()
                assert self.release.wait(5)
            return AssistantTurn(tool_calls=self.tool_calls)
        self.followup = [dict(message) for message in messages]
        return AssistantTurn(content="Follow-up complete.")


def png_bytes(color="blue") -> bytes:
    buf = BytesIO()
    Image.new("RGB", (2, 2), color=color).save(buf, "PNG")
    return buf.getvalue()


def parse_sse(text: str) -> list[dict]:
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


def saved_message_id(events: list[dict]) -> str:
    return next(event["message_id"] for event in events if event["type"] == "message_saved")


def new_client(
    backend, *, base_url=BASE_URL, raise_server_exceptions: bool = True, **kwargs
) -> TestClient:
    return TestClient(
        create_app(backend, autostart=False, **kwargs),
        base_url=base_url,
        raise_server_exceptions=raise_server_exceptions,
    )


def user_msg(content: str, mid: str = "u", **extra) -> dict:
    return {"type": "message", "role": "user", "id": mid, "content": content, **extra}


def assistant_msg(content: str, mid: str = "a", **extra) -> dict:
    return {"type": "assistant", "id": mid, "content": content, **extra}


def make_gated_client_pair(backend):
    model = GatedModel()
    backend._runtime.model = model
    app = create_app(backend, autostart=False)
    return model, app, TestClient(app, base_url=BASE_URL), TestClient(app, base_url=BASE_URL)


def assert_error(resp, status: int, code: str | None = None):
    assert resp.status_code == status, resp.text
    if code is not None:
        assert resp.json()["error"]["code"] == code


def gate_tools(monkeypatch, conversation=None, *, gate_second=False):
    """拦截工具执行与插入占位，返回 (offer_reached, entered, release)。"""
    offer_reached = threading.Event()
    entered = threading.Event()
    release = threading.Event()
    original_results = agent_turn_runner._tool_results

    if conversation is not None:
        original_offer = conversation.insert_message

        def offer(*args):
            result = original_offer(*args)
            if result is not None:
                offer_reached.set()
            return result

        monkeypatch.setattr(conversation, "insert_message", offer)

    if gate_second:

        def gated_results(*args, **kwargs):
            results = original_results(*args, **kwargs)
            yield next(results)
            entered.set()
            assert release.wait(5)
            yield from results

    else:

        def gated_results(*args, **kwargs):
            entered.set()
            assert release.wait(5)
            return original_results(*args, **kwargs)

    monkeypatch.setattr(agent_turn_runner, "_tool_results", gated_results)
    return offer_reached, entered, release


@pytest.fixture
def backend(tmp_path, monkeypatch):
    # 并发断言只计聊天与沉淀任务；模拟模型没有厂商元数据。
    monkeypatch.setattr("syvrio.backend.infra.llm.catalog.model_metadata", lambda _: {})
    monkeypatch.setattr(distillation, "ask", lambda *args: distillation.Result(memories=[]))
    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(
            provider="custom", model="fake", api_key_env="SYVRIO_WEB_TEST_KEY", base_url=""
        ),
        chat=ChatConfig(
            auto_recall=0, recall_rewrite=False, extract_on_exit=False, max_tool_steps=4
        ),
        retrieval=RetrievalConfig(method="keyword"),
        search=SearchConfig(enabled=False, auto_start=False),
    )
    service = MemoryService(config)
    service.initialize_files()
    owner = WebBackend(service=service)
    owner._runtime.model = FakeModel([])
    owner.startup()
    yield owner
    owner.shutdown()


@pytest.fixture
def client(backend):
    return TestClient(create_app(backend, autostart=False), base_url=BASE_URL)


def test_local_operation_distinguishes_unknown_operation_from_domain_error(backend):
    # 「操作名不存在」固定为 Unknown operation.；操作内部的领域性 KeyError（如
    # review_inference 的 Inference not found.）必须透出真实文案，供 CLI 远程模式定位。
    token = uuid4().hex
    client = new_client(backend, resident_token=token)
    headers = {"X-Syvrio-Token": token}
    unknown = client.post("/api/resident/no_such_operation", json={}, headers=headers)
    assert unknown.status_code == 404 and unknown.json()["error"]["message"] == "Unknown operation."
    review = client.post(
        "/api/resident/review_inference",
        json={"inference_id": "inf-missing", "action": "confirm"},
        headers=headers,
    )
    assert review.status_code == 404 and review.json()["error"]["message"] == "Inference not found."


def test_maintenance_web_queue_and_review(client, backend, monkeypatch):
    task = backend._background.maintenance
    a = backend._service.note("Station coffee is free")
    b = backend._service.note("Coffee is free at the station")
    release = threading.Event()

    def compare(config, prompt, payload, schema):
        assert release.wait(5)
        return schema(
            suggestions=[
                dict(
                    candidate_id=payload["candidates"][0]["id"],
                    kind="duplicate",
                    reason="Same station and offer",
                )
            ]
        )

    monkeypatch.setattr("syvrio.backend.modules.memory.background.maintenance.model.ask", compare)
    try:
        assert client.post("/api/maintenance/run").json()["state"] == "queued"
        assert client.get("/api/maintenance/status").json()["state"] == "queued"
    finally:
        release.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if task.status()["state"] == "completed":
            break
        time.sleep(0.01)
    page = client.get("/api/maintenance").json()
    assert page["job"]["state"] == "completed"
    (row,) = page["items"]
    assert {f["id"] for f in row["facts"]} == {a.id, b.id}
    path = f"/api/maintenance/{row['id']}/review"
    payload = {"action": "deprecate", "selected_id": b.id, "confirmed": False}
    assert client.post(path, json=payload).status_code == 409
    assert backend._service.store.find(a.id) == a
    payload["confirmed"] = True
    assert client.post(path, json=payload).json() == {"state": "applied"}
    assert client.post(path, json=payload).status_code == 409
    assert client.get("/api/maintenance").json()["items"] == []
    assert backend._service.store.find(a.id).status == "deprecated"


def test_manual_memory_browser_and_source_comparison(client, backend):
    def create(topic, text):
        payload = dict(topic=topic, text=text, request_id=uuid4().hex, confirmed=False)
        assert client.post("/api/memories", json=payload).status_code == 409
        payload["confirmed"] = True
        response = client.post("/api/memories", json=payload)
        assert response.status_code == 200, response.text
        assert client.post("/api/memories", json=payload).json() == response.json()
        return response.json()

    first = create("test/one", "Synthetic 100% match A")
    second = create("test/two", "Synthetic 100% match B")
    create("test/two", "Unrelated")
    sources = [first["id"], second["id"]]
    inference = backend._service.propose_inference("Synthetic observation", sources, "habit")
    backend._service.review_inference(inference.id, "confirm")

    params = {"q": "100% MATCH", "limit": 1}
    page = client.get("/api/memories", params=params).json()
    more = client.get("/api/memories", params={**params, "after": page["next"]}).json()
    assert [p["entries"][0]["id"] for p in [page, more]] == sorted(sources)
    assert more["next"] is None
    scoped = client.get("/api/memories", params={"q": "%", "topic": "test/one"}).json()
    assert [r["id"] for r in scoped["entries"]] == [first["id"]]

    url = "/api/memories/" + first["id"]
    edit = dict(expected_revision=first["revision"], text="Corrected synthetic A", confirmed=False)
    assert client.put(url, json=edit).status_code == 409
    edit["confirmed"] = True
    assert client.put(url, json=edit).json()["id"] == first["id"]
    assert client.put(url, json=edit).status_code == 409
    comparison = client.get(f"/api/inferences/{inference.id}/sources").json()["sources"]
    by_id = {s["id"]: s for s in comparison}
    assert set(by_id) == set(sources)
    assert by_id[first["id"]]["cited"]["text"] == "Synthetic 100% match A"
    assert by_id[first["id"]]["current"]["text"] == edit["text"]
    assert by_id[second["id"]]["cited"] == by_id[second["id"]]["current"]
    assert backend._service.list_inferences()[0].status == "confirmed"
    assert client.get("/api/inferences/missing/sources").status_code == 404


def test_paginated_inbox_and_inferences_endpoints(client, backend):
    from syvrio.backend.modules.memory import PendingItem

    service = backend._service
    fact_a = service.note("Synthetic base fact A.", topic="test/base")
    fact_b = service.note("Synthetic base fact B.", topic="test/base")
    items = [
        PendingItem(
            id="pend-1", topic="test/one", text="Synthetic candidate alpha", question="Keep alpha?"
        ),
        PendingItem(
            id="pend-2", topic="test/two", text="Synthetic candidate beta", question="Keep beta?"
        ),
        PendingItem(id="pend-3", topic="test/three", text="Unrelated item", question="Keep it?"),
    ]
    for item in items:
        service.queue.add(item)
    p1, p2, p3 = items
    h1 = service.propose_inference("Synthetic hypothesis one", [fact_a.id], "habit")
    h2 = service.propose_inference("Synthetic hypothesis two", [fact_b.id], "habit")
    c1 = service.propose_inference("Confirmed inference", [fact_a.id], "habit")
    service.review_inference(c1.id, "confirm")

    assert client.get("/api/inbox/counts").json() == {
        "facts": 3,
        "inferences": 2,
        "suggestions": 0,
        "total": 5,
    }
    assert client.get("/api/documents/counts").json() == {
        "confirmed_inferences": 1,
        "deprecated_inferences": 0,
        "inferences": 1,
    }

    p_first = client.get("/api/pending", params={"q": "Synthetic", "limit": 1}).json()
    assert p_first["total"] == 2 and [r["id"] for r in p_first["items"]] == [p1.id]
    p_next = client.get(
        "/api/pending", params={"q": "Synthetic", "after": p_first["next"], "limit": 1}
    ).json()
    assert [r["id"] for r in p_next["items"]] == [p2.id] and p_next["next"] is None

    assert (
        client.post(
            f"/api/pending/{p1.id}/resolve", json={"action": "approve", "confirmed": False}
        ).status_code
        == 409
    )
    resolved = client.post(
        f"/api/pending/{p1.id}/resolve",
        json={"action": "edit", "text": "Edited alpha", "confirmed": True},
    )
    assert resolved.status_code == 200 and resolved.json()["pending_count"] == 2
    assert (
        client.post(
            f"/api/pending/{p3.id}/resolve", json={"action": "reject", "confirmed": True}
        ).json()["pending_count"]
        == 1
    )
    assert (
        client.post(
            f"/api/pending/{p3.id}/resolve", json={"action": "reject", "confirmed": True}
        ).status_code
        == 404
    )

    inf_page = client.get(
        "/api/inferences", params={"status": "hypothesis", "q": "Synthetic", "limit": 1}
    ).json()
    assert inf_page["total"] == 2 and len(inf_page["items"]) == 1 and inf_page["next"] is not None
    inf_more = client.get(
        "/api/inferences",
        params={"status": "hypothesis", "q": "Synthetic", "after": inf_page["next"], "limit": 1},
    ).json()
    assert {inf_page["items"][0]["id"], inf_more["items"][0]["id"]} == {h1.id, h2.id}
    assert inf_more["next"] is None

    assert (
        client.post(
            f"/api/inferences/{h1.id}/resolve", json={"action": "approve", "confirmed": False}
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/inferences/{h1.id}/resolve", json={"action": "approve", "confirmed": True}
        ).json()["status_after"]
        == "confirmed"
    )
    assert (
        client.post(
            f"/api/inferences/{h2.id}/resolve", json={"action": "reject", "confirmed": True}
        ).json()["status_after"]
        == "deprecated"
    )
    assert client.get("/api/documents/counts").json() == {
        "confirmed_inferences": 2,
        "deprecated_inferences": 1,
        "inferences": 3,
    }
    assert client.get("/api/maintenance").json()["total"] == 0


def test_inbox_topic_filter_and_topic_directory(client, backend):
    from syvrio.backend.modules.memory import PendingItem

    service = backend._service
    fact_a = service.note("Synthetic base fact A.", topic="test/base")
    items = [
        PendingItem(
            id="pend-t1", topic="test/one", text="Synthetic candidate alpha", question="Keep alpha?"
        ),
        PendingItem(
            id="pend-t2", topic="test/two", text="Synthetic candidate beta", question="Keep beta?"
        ),
    ]
    for item in items:
        service.queue.add(item)
    h1 = service.propose_inference("Synthetic hypothesis one", [fact_a.id], "habit")
    h2 = service.propose_inference("Synthetic hypothesis two", [fact_a.id], "routine")

    # 不传 topic 时保持原有行为：返回全部待审事实与全部待审主题列表。
    everything = client.get("/api/pending").json()
    assert {row["id"] for row in everything["items"]} == {"pend-t1", "pend-t2"}
    assert everything["total"] == 2
    assert everything["topics"] == ["test/one", "test/two"]

    scoped = client.get("/api/pending", params={"topic": "test/one"}).json()
    assert [row["id"] for row in scoped["items"]] == ["pend-t1"]
    assert scoped["total"] == 1 and scoped["next"] is None
    assert scoped["topics"] == ["test/one", "test/two"]
    assert scoped["items"][0]["created_at"]
    assert client.get("/api/pending", params={"topic": "test/missing"}).json() == {
        "items": [],
        "total": 0,
        "next": None,
        "topics": ["test/one", "test/two"],
    }

    hypotheses = client.get("/api/inferences", params={"status": "hypothesis"}).json()
    assert {row["id"] for row in hypotheses["items"]} == {h1.id, h2.id}
    assert hypotheses["topics"] == ["habit", "routine"]
    habit_only = client.get(
        "/api/inferences", params={"status": "hypothesis", "topic": "habit"}
    ).json()
    assert [row["id"] for row in habit_only["items"]] == [h1.id]
    assert habit_only["total"] == 1
    assert habit_only["topics"] == ["habit", "routine"]
    assert habit_only["items"][0]["created_at"] and habit_only["items"][0]["updated_at"]
    assert client.get(
        "/api/inferences", params={"status": "hypothesis", "topic": "missing"}
    ).json() == {"items": [], "total": 0, "next": None, "topics": ["habit", "routine"]}

    directory = client.get("/api/topics").json()["topics"]
    assert {row["topic"] for row in directory} >= {"test/base"}
    assert all({"topic", "title", "entries", "updated"} <= set(row) for row in directory)


def test_memory_edit_conflict_reloads_only_the_active_entry(client, backend):
    added = client.post(
        "/api/memories",
        json=dict(topic="notes", text="Original text", request_id=uuid4().hex, confirmed=True),
    ).json()
    url = "/api/memories/" + added["id"]
    original = client.get(url).json()

    def save(revision, text):
        return client.put(url, json=dict(text=text, expected_revision=revision, confirmed=True))

    latest = save(original["revision"], "Updated elsewhere").json()
    stale = save(original["revision"], "My draft")
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "memory_changed"
    assert "Updated elsewhere" not in stale.text and "My draft" not in stale.text
    reread = client.get(url).json()
    assert reread == {**latest, "text": "Updated elsewhere", "topic": original["topic"]}
    assert save(reread["revision"], "Merged draft").status_code == 200
    assert client.get(url).json()["text"] == "Merged draft"

    backend._service.deprecate(added["id"])
    for unavailable in (client.get(url), save(latest["revision"], "Must not restore the entry")):
        assert unavailable.status_code == 404
        assert unavailable.json()["error"]["code"] == "memory_unavailable"
    assert client.get("/api/memories/missing").status_code == 404


def test_memory_detail_context_edit_deprecate_and_semantic_search(client, backend):
    added = client.post(
        "/api/memories",
        json=dict(
            topic="notes",
            text="Synthetic detail fact",
            request_id=uuid4().hex,
            confirmed=True,
        ),
    ).json()
    url = "/api/memories/" + added["id"]

    detail = client.get(url + "/detail")
    assert detail.status_code == 200
    body = detail.json()
    assert (body["text"], body["status"], body["context"], body["source"]) == (
        "Synthetic detail fact",
        "active",
        None,
        None,
    )
    assert body["revision"] == added["revision"]

    context_url = url + "/context"
    patch = {"location": "Synthetic Hall", "event_time": "2026-01"}
    unconfirmed = {"context": patch, "expected_revision": body["revision"], "confirmed": False}
    assert client.put(context_url, json=unconfirmed).status_code == 409
    saved = client.put(context_url, json={**unconfirmed, "confirmed": True})
    assert saved.status_code == 200 and saved.json()["context"] == patch
    revision = saved.json()["revision"]
    assert revision > body["revision"]

    stale = client.put(
        context_url,
        json={
            "context": {"location": "Other"},
            "expected_revision": body["revision"],
            "confirmed": True,
        },
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "memory_changed"
    invalid = client.put(
        context_url,
        json={
            "context": {"event_time": "2026-13"},
            "expected_revision": revision,
            "confirmed": True,
        },
    )
    assert invalid.status_code == 422

    cleared = client.put(
        context_url,
        json={"context": {"location": None}, "expected_revision": revision, "confirmed": True},
    )
    assert cleared.status_code == 200 and cleared.json()["context"] == {"event_time": "2026-01"}
    revision = cleared.json()["revision"]

    # 语义检索按检索器排序，支持按 topic 过滤；弃用后的事实不再出现。
    search = client.get("/api/memories/search", params={"q": "Synthetic detail", "topic": "notes"})
    assert search.status_code == 200
    payload = search.json()
    assert payload["mode"] == "keyword"
    assert [hit["id"] for hit in payload["hits"]] == [added["id"]]
    assert payload["hits"][0]["context"] == {"event_time": "2026-01"}
    assert client.get("/api/memories/search", params={"q": "  "}).status_code == 422

    # 详情包含版本历史（memory_versions）与 supersedes 演进链。
    detail_after_edits = client.get(url + "/detail").json()
    assert len(detail_after_edits["versions"]) >= 3
    assert [node["id"] for node in detail_after_edits["chain"]] == [added["id"]]
    assert detail_after_edits["chain"][0]["current"] is True

    deprecate_url = url + "/deprecate"
    assert (
        client.post(
            deprecate_url, json={"expected_revision": revision, "confirmed": False}
        ).status_code
        == 409
    )
    stale_deprecate = client.post(
        deprecate_url, json={"expected_revision": added["revision"], "confirmed": True}
    )
    assert stale_deprecate.status_code == 409
    assert stale_deprecate.json()["error"]["code"] == "memory_changed"
    retired = client.post(deprecate_url, json={"expected_revision": revision, "confirmed": True})
    assert retired.status_code == 200 and retired.json()["status"] == "deprecated"

    # 已弃用条目仍可查看详情与历史，但不能再次弃用，且不出现在语义检索中。
    retired_detail = client.get(url + "/detail")
    assert retired_detail.status_code == 200
    assert retired_detail.json()["status"] == "deprecated"
    assert (
        client.post(
            deprecate_url, json={"expected_revision": revision, "confirmed": True}
        ).status_code
        == 404
    )
    assert client.get("/api/memories/search", params={"q": "Synthetic detail"}).json()["hits"] == []


def test_soul_document_api_requires_confirmation_and_hot_reloads(client, backend):
    from syvrio.backend.modules.memory import DEFAULT_PERSONA, SOUL_MAX_TOKENS

    initial = client.get("/api/soul")
    assert initial.status_code == 200
    body = initial.json()
    assert body["default_text"] == DEFAULT_PERSONA
    assert body["max_tokens"] == SOUL_MAX_TOKENS
    assert body["truncated"] is False

    unconfirmed = client.put("/api/soul", json={"text": "Custom persona", "confirmed": False})
    assert unconfirmed.status_code == 409
    assert unconfirmed.json()["error"]["code"] == "confirmation_required"

    null_bytes = client.put("/api/soul", json={"text": "bad\x00persona", "confirmed": True})
    assert null_bytes.status_code == 422

    updated = client.put(
        "/api/soul",
        json={"text": "你是克制的本地研究助手，回答尽量简明。", "confirmed": True},
    )
    assert updated.status_code == 200
    saved = updated.json()
    assert saved["exists"] is True
    assert saved["text"] == "你是克制的本地研究助手，回答尽量简明。"
    assert saved["tokens"] > 0
    assert saved["truncated"] is False
    assert not (backend._service.paths.vault_dir / "SOUL.md").exists()
    with transaction(backend._service.paths, write=False) as db:
        assert (
            db.execute("SELECT body FROM soul WHERE singleton=1").fetchone()["body"]
            == "你是克制的本地研究助手，回答尽量简明。"
        )
    assert "你是克制的本地研究助手" in backend._runtime._system_prompt()

    long_text = "测试人设 " * 1500
    over = client.put("/api/soul", json={"text": long_text, "confirmed": True})
    assert over.status_code == 200
    assert over.json()["tokens"] > SOUL_MAX_TOKENS
    assert over.json()["truncated"] is True

    cleared = client.put("/api/soul", json={"text": "", "confirmed": True})
    assert cleared.status_code == 200
    assert cleared.json()["text"] == ""
    assert cleared.json()["tokens"] == 0
    assert DEFAULT_PERSONA in backend._runtime._system_prompt()


def collect(client, message="hi", session_id=None):
    with client.stream(
        "POST",
        "/api/chat",
        json={"message": message, "session_id": session_id},
    ) as response:
        assert response.status_code == 200, response.text
        events = []
        for line in response.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
        return events


def types(events):
    return [event["type"] for event in events]


def test_gateway_preserves_attachment_if_range(resident_backend):
    from dataclasses import asdict

    from syvrio.backend.infra.persistence.attachments import AttachmentBatch
    from syvrio.clients.web.gateway import create_gateway

    owner, resident = resident_backend
    sessions = owner._sessions
    session = sessions.create()
    data = b"synthetic attachment"
    batch = AttachmentBatch.stage(sessions.attachments_dir, [("notes.txt", BytesIO(data))])
    with batch.sending(sessions.paths):
        item = batch.files[0]
        sessions.append(session, user_msg("notes", "m-file", attachments=[asdict(item)]))
    path = f"/api/sessions/{session.id}/messages/m-file/attachments/{item.id}"
    gateway = create_gateway(resident.base, "127.0.0.1")
    with TestClient(gateway, base_url=BASE_URL) as browser:
        full = browser.get(path)
        assert full.status_code == 200 and full.content == data
        current = browser.get(
            path, headers={"Range": "bytes=0-4", "If-Range": full.headers["etag"]}
        )
        assert current.status_code == 206 and current.content == data[:5]
        stale = browser.get(path, headers={"Range": "bytes=0-4", "If-Range": '"outdated"'})
        assert stale.status_code == 200 and stale.content == data


def test_image_only_message_has_no_synthetic_text(client, backend):
    class Model(FakeModel):
        def chat(self, messages, tools, **kwargs):
            parts = messages[-1]["content"]
            assert any(part.get("type") == "image_url" for part in parts)
            assert all("请分析附件内容" not in str(part) for part in parts)
            return AssistantTurn(content="已查看图片。")

    backend._runtime.model = Model([])
    response = client.post(
        "/api/chat/attachments",
        data={"message": ""},
        files=[("files", ("picture.png", png_bytes(), "image/png"))],
    )
    events = parse_sse(response.text)
    assert response.status_code == 200 and events[-1]["type"] == "done", response.text
    record = client.get(f"/api/sessions/{events[-1]['session_id']}").json()["items"][0]
    assert record["content"] == ""
    assert [item["name"] for item in record["attachments"]] == ["picture.png"]
    empty = client.post("/api/chat", json={"message": ""})
    assert empty.status_code == 422 and empty.json()["error"]["code"] == "invalid_request"


def test_document_upload_parses_before_the_turn_and_rejects_unreadable_files(
    client, backend, monkeypatch
):
    from syvrio.backend.modules.chat.service import file_tools

    class Model(FakeModel):
        def chat(self, messages, tools, **kwargs):
            if messages[-1]["role"] == "tool":
                assert "synthetic document body" in messages[-1]["content"]
                return AssistantTurn(content="Read the document.")
            return AssistantTurn(
                tool_calls=[ToolCall("read", "read_file", {"path": "1. notes.txt"})]
            )

    backend._runtime.model = Model([])
    # 上传阶段已经完成抽取；本轮 read_file 只能命中 Runtime 缓存。
    monkeypatch.setattr(
        file_tools,
        "read_document",
        lambda *args, **kwargs: pytest.fail("reparsed an uploaded document"),
    )
    response = client.post(
        "/api/chat/attachments",
        data={"message": "Summarize this file"},
        files=[("files", ("notes.txt", b"synthetic document body"))],
    )
    events = parse_sse(response.text)
    assert response.status_code == 200 and events[-1]["type"] == "done", response.text
    assert events[-1]["text"] == "Read the document."

    rejected = client.post(
        "/api/chat/attachments",
        data={"message": "Read this"},
        files=[("files", ("broken.txt", b"\xff"))],
    )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "invalid_upload"
    assert "broken.txt" in rejected.json()["error"]["message"]
    incoming = backend._service.paths.attachments_dir / ".incoming"
    if incoming.exists():
        assert not list(incoming.iterdir())


def test_mixed_attachments_reach_model_and_survive_move(client, backend, tmp_path, monkeypatch):
    import errno
    from shutil import copytree
    from unittest.mock import MagicMock

    from typer.testing import CliRunner

    from syvrio.backend.infra.base.paths import SyvrioPaths
    from syvrio.backend.infra.persistence.attachment_objects import original_path
    from syvrio.backend.modules.sessions.api import AttachmentDownload
    from syvrio.backend.modules.sessions.repo.store import SessionStore
    from syvrio.cli.commands import app as cli

    data = png_bytes()
    secret_path = tmp_path / "local-only.txt"
    secret_path.write_text("must stay local", encoding="utf-8")

    class Model(FakeModel):
        def chat(self, messages, tools, **kwargs):
            if messages[-1]["role"] == "tool":
                assert "synthetic document" in messages[-1]["content"]
                return AssistantTurn(content="Verified both attachments.")
            parts = messages[-1]["content"]
            expected_url = "data:image/png;base64," + base64.b64encode(data).decode()
            assert any(part.get("image_url", {}).get("url") == expected_url for part in parts)
            schema = next(t["function"] for t in tools if t["function"]["name"] == "read_file")
            assert schema["parameters"]["properties"]["path"]["enum"] == ["1. notes.txt"]
            return AssistantTurn(
                tool_calls=[ToolCall("read", "read_file", {"path": "1. notes.txt"})]
            )

    backend._runtime.model = Model([])
    response = client.post(
        "/api/chat/attachments",
        data={"message": f'Analyze these files "{secret_path}"'},
        files=[
            ("files", ("notes.txt", b"synthetic document")),
            ("files", ("renamed.txt", b"synthetic document")),
            ("files", ("picture.png", data)),
        ],
    )
    events = parse_sse(response.text)
    assert response.status_code == 200 and events[-1]["type"] == "done", response.text
    assert events[-1]["text"] == "Verified both attachments."
    sid = events[-1]["session_id"]
    record = client.get(f"/api/sessions/{sid}").json()["items"][0]
    assert [file["name"] for file in record["attachments"]] == ["notes.txt", "picture.png"]
    saved = next(event for event in events if event["type"] == "message_saved")
    assert saved["attachments"] == [
        {key: item[key] for key in ("id", "name", "media_type", "size")}
        for item in record["attachments"]
    ]
    file_id = record["attachments"][1]["id"]
    draft = client.get(f"/api/sessions/{sid}/messages/{record['id']}/draft")
    assert draft.status_code == 200 and draft.json()["text"] == record["content"]
    assert [item["name"] for item in draft.json()["attachments"]] == ["notes.txt", "picture.png"]
    assert all(item["message_id"] == record["id"] for item in draft.json()["attachments"])
    url = f"/api/sessions/{sid}/messages/{record['id']}/attachments/{file_id}"
    # 下载线程与持锁的测试线程并发，不能重新加载整段历史。
    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
        patch.setattr(backend._sessions, "load", lambda *a, **kw: pytest.fail("full load"))
        with transaction(backend._service.paths):
            download = pool.submit(client.get, url).result(timeout=3)
    assert download.content == data
    assert download.headers["content-disposition"].startswith("attachment;")

    snapshot_paths = []
    original_send = AttachmentDownload.__call__
    live = original_path(backend._service.paths.attachments_dir, file_id)

    async def send_after_removal(resp, scope, receive, send):
        snapshot_paths.append(resp.path)
        live.unlink()
        await original_send(resp, scope, receive, send)

    with monkeypatch.context() as patch:
        patch.setattr(AttachmentDownload, "__call__", send_after_removal)
        ranged = client.get(url, headers={"Range": "bytes=1-5"})
        assert ranged.status_code == 206 and ranged.content == data[1:6]
        assert ranged.headers["content-range"] == f"bytes 1-5/{len(data)}"
        assert not snapshot_paths[0].parent.exists()
        assert client.get(url).status_code == 404
    live.write_bytes(data)

    open_path = Path.open
    failed_directories = []

    def open_full_destination(path, mode="r", *args, **kwargs):
        if path.name == "content" and mode == "xb":
            failed_directories.append(path.parent)
            destination = MagicMock()
            destination.__enter__.return_value.write.side_effect = OSError(errno.ENOSPC, "full")
            return destination
        return open_path(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", open_full_destination)
        failure = client.get(url)
        assert failure.status_code == 507
        assert failure.json()["error"]["code"] == "download_storage_full"
        assert failed_directories and not failed_directories[0].exists()
    preview = client.get(url, params={"preview": True})
    assert preview.content == data and preview.headers["content-type"] == "image/png"
    assert preview.headers["content-disposition"].startswith("inline;")
    assert preview.headers["x-content-type-options"] == "nosniff"
    doc_url = url.rsplit("/", 1)[0] + "/" + record["attachments"][0]["id"]
    assert (
        client.get(doc_url + "?preview=true").headers["content-type"] == "application/octet-stream"
    )
    backend._background.stop()
    assert client.post(f"/api/sessions/{sid}/archive").status_code == 200
    assert client.get(url).status_code == 404
    assert client.get(url, params={"archived": True}).content == data
    assert client.get(url + "?archived=true&preview=true").headers["content-type"] == "image/png"
    assert client.post(f"/api/sessions/{sid}/restore").status_code == 200
    assert client.get(url).content == data
    paths = backend._service.paths
    live.write_bytes(b"x" * len(data))
    assert client.get(url + "?preview=true").status_code == 404
    live.unlink()
    assert client.get(url + "?preview=true").status_code == 404
    live.write_bytes(data)
    # 完成在线校验后停服再搬迁，确保数据库、WAL 和后端独占锁均已释放。
    backend.shutdown()
    moved = SyvrioPaths(tmp_path / "moved-vault", tmp_path / "moved-runtime")
    copytree(paths.vault_dir, moved.vault_dir)
    sessions = SessionStore(moved)
    assert sessions.verify_attachments() == (2, [])
    command = ["verify-attachments", "--vault", str(moved.vault_dir)]
    result = CliRunner().invoke(cli, command)
    assert result.exit_code == 0 and "Verified 2 attachment(s)" in result.output
    assert not moved.runtime_dir.exists()
    path = original_path(moved.attachments_dir, file_id)
    path.write_bytes(b"x" * len(data))
    count, errors = sessions.verify_attachments()
    assert count == 1 and len(errors) == 1 and "checksum" in errors[0]
    path.unlink()
    result = CliRunner().invoke(cli, command)
    assert result.exit_code == 1 and "picture.png" in result.output and "missing" in result.output


def test_latest_message_actions_use_the_saved_id_and_reject_an_outdated_view(client, backend):
    first = collect(client, "same question")
    sid = first[-1]["session_id"]
    first_mid = saved_message_id(first)
    second = collect(client, "same question", sid)
    second_mid = saved_message_id(second)
    assert first_mid != second_mid
    assert client.get(f"/api/sessions/{sid}/messages/{first_mid}/draft").status_code == 409
    body = {"line": "/undo", "session_id": sid, "expected_message_id": first_mid}
    assert client.post("/api/commands", json=body).json()["status"] == "confirm_required"
    body["confirmed"] = True
    assert client.post("/api/commands", json=body).json()["status"] == "error"
    assert len(backend._sessions.load(sid).messages) == 2
    body["expected_message_id"] = second_mid
    result = client.post("/api/commands", json=body).json()
    assert result["status"] == "ok" and result["data"]["restored"] == "same question"
    assert [record["id"] for record in backend._sessions.load(sid).messages] == [first_mid]


def test_web_chat_paths_do_not_authorize_server_files(backend, client, tmp_path):
    path = tmp_path / "private.txt"
    path.write_text("local only", encoding="utf-8")

    class Model(FakeModel):
        def chat(self, messages, tools, **kwargs):
            names = {tool["function"]["name"] for tool in tools}
            assert not {"read_file", "import_file"}.intersection(names)
            return AssistantTurn(content="No local file access.")

    backend._runtime.model = Model([])
    assert collect(client, f'Read "{path}"')[-1]["text"] == "No local file access."
    assert (
        client.post("/api/chat/attachments", files=[("files", ("bad.png", b"invalid"))]).status_code
        == 422
    )


def test_clients_generate_in_parallel_and_share_fifo_for_the_same_session(client, backend):
    first, second = (backend._sessions.create().id for _ in range(2))
    peer = TestClient(client.app, base_url=BASE_URL, headers={"X-Syvrio-View": "a" * 32})
    observer = TestClient(client.app, base_url=BASE_URL, headers={"X-Syvrio-View": "b" * 32})
    entered = {label: threading.Event() for label in ("one", "two")}
    finish = threading.Event()

    class Model(FakeModel):
        def chat(self, messages, tools, on_delta=None, cancel=None, *, on_reasoning=None):
            label = messages[-1]["content"].splitlines()[-1]
            if label in entered:
                entered[label].set()
                assert finish.wait(10)
            return AssistantTurn(content=f"reply {label}")

    backend._runtime.model = Model([])
    for tab, target in ((client, first), (peer, second), (observer, first)):
        assert tab.post(f"/api/sessions/{target}/switch").status_code == 200
    with ThreadPoolExecutor(max_workers=4) as pool:
        a = pool.submit(collect, client, "one", first)
        b = pool.submit(collect, peer, "two", second)
        try:
            assert all(event.wait(5) for event in entered.values())
            first_turn = client.get("/api/health").json()["active_turn_id"]
            second_turn = peer.get("/api/health").json()["active_turn_id"]
            assert observer.get("/api/health").json()["active_turn_id"] == first_turn
            assert first_turn and second_turn and first_turn != second_turn
            assert not peer.post("/api/chat/cancel", json={"turn_id": first_turn}).json()[
                "cancelled"
            ]
            queued = pool.submit(collect, observer, "next", first)
            for _ in range(200):
                if backend.scheduling.queue_state()["waiting"]:
                    break
                time.sleep(0.005)
            assert backend.scheduling.queue_state()["waiting"] and not queued.done()
        finally:
            finish.set()
        assert [item.result()[-1]["type"] for item in (a, b, queued)] == ["done"] * 3
    assert backend._sessions.load(first).user_texts() == ["one", "next"]
    assert backend._sessions.load(second).user_texts() == ["two"]
    assert observer.post("/api/sessions").status_code == 201
    assert any(
        row["current"] and row["id"] == first for row in client.get("/api/sessions").json()["items"]
    )


@pytest.mark.parametrize("destination", ["existing", "new", "command"])
def test_one_view_can_leave_a_running_session_and_return_to_its_queue(client, backend, destination):
    model = GatedModel()
    backend._runtime.model = model
    other = backend._sessions.create().id

    def send(text, session):
        response = client.post("/api/chat?receipt=1", json={"message": text, "session_id": session})
        assert response.status_code == 202, response.text
        return response.json()

    first = send("first", None)
    sid = first["session_id"]
    try:
        assert model.entered.wait(5)
        queued = send("second", sid)
        if destination == "existing":
            moved = client.post(f"/api/sessions/{other}/switch")
        elif destination == "new":
            moved = client.post("/api/sessions")
        else:
            moved = client.post("/api/commands", json={"line": "/new", "session_id": sid})
        assert moved.is_success, moved.text
        if destination == "command":
            assert moved.json()["status"] == "ok"
        away = client.get("/api/chat/queue").json()
        assert away["session_id"] == (other if destination == "existing" else None)
        assert away["active"] is None and away["waiting"] == []
        assert not client.post("/api/chat/cancel", json={"turn_id": first["turn_id"]}).json()[
            "cancelled"
        ]
        assert client.get(f"/api/chat/turns/{first['turn_id']}").status_code == 404
        assert client.post(f"/api/sessions/{sid}/archive").status_code == 409
        assert client.post(f"/api/sessions/{sid}/switch").is_success
        returned = client.get("/api/chat/queue").json()
        assert returned["active"]["turn_id"] == first["turn_id"]
        assert [t["turn_id"] for t in returned["waiting"]] == [queued["turn_id"]]
        assert client.post(f"/api/sessions/{other}/switch").is_success
    finally:
        model.release.set()
    # 即使唯一的视图已切换到别处且尚未返回，两个回合仍会完成。
    assert backend.scheduling.registry.get(queued["turn_id"], sid).finished.wait(10)
    assert backend._sessions.load(sid).user_texts() == ["first", "second"]
    assert client.get("/api/chat/queue").json()["session_id"] == other


def wait_active(backend):
    for _ in range(200):
        if backend.active_turn_id() is not None:
            return backend.active_turn_id()
        time.sleep(0.01)
    raise AssertionError("turn never started")


def test_sidebar_activity_tracks_concurrent_replies_after_leaving_a_view(client, backend):
    views = [{"X-Syvrio-View": uuid4().hex} for _ in range(2)]
    models = [GatedModel(), GatedModel()]
    turns = []

    def observed():
        state = client.get("/api/chat/queue").json()
        assert state["session_id"] is None and state["active"] is None
        return set(state["replying_session_ids"])

    assert observed() == set()
    try:
        for headers, model in zip(views, models, strict=True):
            backend.directory.channel(headers["X-Syvrio-View"])._runtime.model = model
            sent = client.post(
                "/api/chat?receipt=1", headers=headers, json={"message": "Reply status test"}
            )
            assert sent.status_code == 202
            turns.append(sent.json())
            assert model.entered.wait(3)
        assert client.post("/api/view/disconnect", headers=views[0]).is_success
        assert observed() == {turn["session_id"] for turn in turns}

        stopped = client.post(
            "/api/chat/cancel", headers=views[1], json={"turn_id": turns[1]["turn_id"]}
        )
        assert stopped.json()["cancelled"]
        models[1].release.set()
        assert backend.scheduling.registry.get(
            turns[1]["turn_id"], turns[1]["session_id"]
        ).finished.wait(5)
        assert observed() == {turns[0]["session_id"]}
    finally:
        for model in models:
            model.release.set()
    assert backend.scheduling.registry.get(
        turns[0]["turn_id"], turns[0]["session_id"]
    ).finished.wait(5)
    assert observed() == set()


# 健康检查、会话与历史


def test_health_and_openapi(client, backend):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok" and body["provider"] == "custom"
    assert body["busy"] is False
    assert isinstance(body["thinking_effort"], str) and isinstance(body["thinking_options"], list)
    assert body["pending_count"] == 0
    assert body["dream_state"] == body["maintenance_state"] == "idle"
    assert body["distillation_state"] == "idle"
    assert client.get("/openapi.json").status_code == 200


def test_context_usage_tracks_requested_session_without_switching(client, backend):
    config = backend._service.config.chat
    config.reserve_output_tokens = 10000
    config.compact_threshold = 0.75
    empty = client.get("/api/context-usage").json()
    assert empty == {
        "session_id": None,
        "used": 0,
        "limit": backend._app_service.settings.context_window,
        "compact_threshold": 0.75,
        "compaction_trigger_tokens": int(
            (backend._app_service.settings.context_window - 10000) * 0.75
        ),
    }
    session = backend._sessions.create()
    backend._sessions.append(
        session, {"type": "message", "role": "user", "content": "Synthetic context sample."}
    )
    response = client.get("/api/context-usage", params={"session_id": session.id})
    assert response.status_code == 200
    data = response.json()
    assert data["session_id"] == session.id
    assert data["used"] == backend._conversation.estimate_usage(session) > 0
    assert backend._conversation.current_id is None
    assert client.get("/api/context-usage", params={"session_id": "../vault"}).status_code == 422


@pytest.mark.parametrize("stop", [False, True], ids=["finish", "cancel"])
def test_context_usage_tracks_only_the_saved_active_tool_chain(client, backend, stop):
    from syvrio.backend.infra.base.tokens import estimate_tokens
    from syvrio.backend.infra.llm.stream import _reasoning_route

    runtime, store, conversation = backend._runtime, backend._sessions, backend._conversation
    config = replace(
        backend._service.config.llm,
        provider="qianwen",
        model="glm-5.3",
        base_url="https://maas.qianwenaiapi.com/compatible-mode/v1",
    )
    runtime.reload_llm(replace(backend._service.config, llm=config))
    source, policy = _reasoning_route(config)
    assert policy == "turn"
    sid = store.create().id
    assert client.post(f"/api/sessions/{sid}/switch").status_code == 200
    session = runtime.current

    def save_call(mid, thought):
        store.append(
            session,
            assistant_msg(
                "",
                mid,
                tool_calls=[{"id": mid, "name": "recall", "arguments": {}}],
                reasoning={"text": thought, "source": source},
            ),
        )

    def check(thought=""):
        resp = client.get("/api/context-usage", params={"session_id": sid})
        assert resp.status_code == 200
        assert resp.json()["used"] == runtime.estimate_usage(session) + estimate_tokens(thought)

    store.append(session, user_msg("Old turn", "old"))
    save_call("old-call", "上次未完成的思考" * 100)
    check()
    conversation.begin_turn(sid)
    tid, thought = conversation.active_turn_id, "本轮工具链思考" * 400
    try:
        check()
        # 快照可能早于消息保存的回调，此时不能把旧回合算作当前回合。
        conversation.bind_user_message("current")
        check()
        store.append(session, user_msg("Next turn", "current"))
        check()
        save_call("new-call", thought)
        check(thought)
        store.append(session, {"type": "tool", "tool_call_id": "new-call", "content": "Result"})
        check(thought)
        if stop:
            resp = client.post("/api/chat/cancel", json={"turn_id": tid})
            assert resp.status_code == 200 and resp.json()["cancelled"]
        else:
            store.append(session, assistant_msg("Final answer"))
        check()
    finally:
        conversation.end_turn(tid)
    check()


def test_session_lifecycle(client, backend):
    before = len(backend._sessions.list())
    created = client.post("/api/sessions")
    assert created.status_code == 201
    body = created.json()
    # 新聊天先打开空视图，发送第一条消息时才创建文件。
    assert body["session_id"] is None
    assert body["draft"] is True
    assert len(backend._sessions.list()) == before

    session = backend._sessions.create()
    listing = client.get("/api/sessions").json()
    assert any(item["id"] == session.id for item in listing["items"])

    history = client.get(f"/api/sessions/{session.id}").json()
    assert history["session_id"] == session.id
    assert history["items"] == []

    switched = client.post(f"/api/sessions/{session.id}/switch")
    assert switched.status_code == 200
    assert switched.json()["session_id"] == session.id
    assert client.get(f"/api/sessions/{session.id}").json()["current"] is True


def test_first_message_persists_the_session(client, backend):
    backend._runtime.model = FakeModel([AssistantTurn(content="hello")])
    before = len(backend._sessions.list())
    events = collect(client)
    assert len(backend._sessions.list()) == before + 1
    # 工作线程在 start 事件之后才创建文件。客户端从后续事件帧中取得真实会话 ID。
    ids = {event["session_id"] for event in events if event.get("session_id")}
    assert len(ids) == 1
    session_id = ids.pop()
    saved = [event for event in events if event["type"] == "message_saved"]
    assert len(saved) == 1 and saved[0]["session_id"] == session_id
    assert types(events).index("message_saved") < types(events).index("content_delta")
    assert backend._sessions.exists(session_id)
    rows = client.get("/api/sessions").json()["items"]
    assert [row["id"] for row in rows if row["current"]] == [session_id]


@pytest.mark.parametrize("reserve_before_tools", [True, False])
def test_web_insert_waits_for_the_model_and_never_splits_a_tool_batch(
    client, backend, monkeypatch, reserve_before_tools
):
    model = backend._runtime.model = RecallOnceModel(gate=True)
    offer_reached, tool_entered, release_tool = gate_tools(monkeypatch, backend._conversation)
    with ThreadPoolExecutor(max_workers=3) as pool:
        stream = pool.submit(collect, client, "original")
        pending_second = None
        try:
            assert model.entered.wait(5)
            payload = {
                "turn_id": backend.active_turn_id(),
                "session_id": backend._conversation.current_id,
            }
            if reserve_before_tools:
                pending = pool.submit(
                    client.post, "/api/chat/insert", json={**payload, "message": "a supplement"}
                )
                assert offer_reached.wait(5) and not pending.done()
                offer_reached.clear()
            model.release.set()
            assert tool_entered.wait(5)
            if reserve_before_tools:
                # 同一批支持连续插入多条：两者都等整批工具结束后按顺序合并注入，不打断工具。
                pending_second = pool.submit(
                    client.post,
                    "/api/chat/insert",
                    json={**payload, "message": "second supplement"},
                )
                assert offer_reached.wait(5)
                assert not pending.done() and not pending_second.done()
            else:
                # 工具执行期间插入会被暂存，等整批工具结果写完才返回。
                pending = pool.submit(
                    client.post, "/api/chat/insert", json={**payload, "message": "a supplement"}
                )
                assert offer_reached.wait(5) and not pending.done()
                assert backend._conversation.current.user_texts() == ["original"]
        finally:
            model.release.set()
            release_tool.set()
        assert pending.result(timeout=5).status_code == 204
        if pending_second is not None:
            assert pending_second.result(timeout=5).status_code == 204
        events = stream.result(timeout=5)
    assert types(events).index("tool_end") < types(events).index("message_inserted")
    inserted_events = [item for item in events if item["type"] == "message_inserted"]
    if reserve_before_tools:
        assert [item["text"] for item in inserted_events] == ["a supplement", "second supplement"]
        assert [message["role"] for message in model.followup[-3:]] == ["tool", "user", "user"]
        assert model.followup[-2]["content"].endswith("\na supplement")
        assert model.followup[-1]["content"].endswith("\nsecond supplement")
        assert backend._conversation.current.user_texts() == [
            "original",
            "a supplement",
            "second supplement",
        ]
        expected_draft = "original\n\na supplement\n\nsecond supplement"
    else:
        assert model.followup[-2]["role"] == "tool" and model.followup[-1]["role"] == "user"
        assert [item["text"] for item in inserted_events] == ["a supplement"]
        assert model.followup[-1]["content"].endswith("\na supplement")
        assert backend._conversation.current.user_texts() == ["original", "a supplement"]
        expected_draft = "original\n\na supplement"
    last_inserted = inserted_events[-1]
    draft = client.get(
        f"/api/sessions/{last_inserted['session_id']}/messages/{last_inserted['message_id']}/draft"
    ).json()
    assert draft["text"] == expected_draft
    undo = client.post("/api/commands", json={"line": "/undo", "confirmed": True}).json()
    assert undo["data"]["restored"] == expected_draft
    assert backend._conversation.current.user_texts() == []


def test_web_insert_between_tools_waits_for_the_whole_batch(client, backend, monkeypatch):
    calls = [
        ToolCall("call-1", "recall", {"query": "first"}),
        ToolCall("call-2", "recall", {"query": "second"}),
    ]
    model = backend._runtime.model = RecallOnceModel(calls)
    offer_reached, second_entered, release_second = gate_tools(
        monkeypatch, backend._conversation, gate_second=True
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        stream = pool.submit(collect, client, "original")
        try:
            assert second_entered.wait(5)
            payload = {
                "turn_id": backend.active_turn_id(),
                "session_id": backend._conversation.current_id,
            }
            pending = pool.submit(
                client.post, "/api/chat/insert", json={**payload, "message": "between tools"}
            )
            assert offer_reached.wait(5) and not pending.done()
            assert backend._conversation.current.user_texts() == ["original"]
        finally:
            release_second.set()
        assert pending.result(timeout=5).status_code == 204
        events = stream.result(timeout=5)
    order = types(events)
    tool_ends = [index for index, kind in enumerate(order) if kind == "tool_end"]
    assert len(tool_ends) == 2 and order.index("message_inserted") > max(tool_ends)
    assert [message["role"] for message in model.followup[-3:]] == ["tool", "tool", "user"]
    assert model.followup[-1]["content"].endswith("\nbetween tools")
    assert backend._conversation.current.user_texts() == ["original", "between tools"]


def test_web_insert_during_last_allowed_tool_batch_replaces_wrap_up(client, backend, monkeypatch):
    backend._runtime.config.max_tool_steps = 1
    model = backend._runtime.model = RecallOnceModel()
    offer_reached, tool_entered, release_tool = gate_tools(monkeypatch, backend._conversation)
    with ThreadPoolExecutor(max_workers=2) as pool:
        stream = pool.submit(collect, client, "original")
        try:
            assert tool_entered.wait(5)
            payload = {
                "turn_id": backend.active_turn_id(),
                "session_id": backend._conversation.current_id,
            }
            pending = pool.submit(
                client.post,
                "/api/chat/insert",
                json={**payload, "message": "last step supplement"},
            )
            assert offer_reached.wait(5) and not pending.done()
        finally:
            release_tool.set()
        assert pending.result(timeout=5).status_code == 204
        events = stream.result(timeout=5)
    assert "message_inserted" in types(events)
    assert model.followup[-2]["role"] == "tool" and model.followup[-1]["role"] == "user"
    assert model.followup[-1]["content"].endswith("\nlast step supplement")
    assert not any(message.get("_tool_wrap_up") for message in model.followup)
    assert not any("已达到工具调用上限" in str(m.get("content", "")) for m in model.followup)
    assert not any(e["type"] == "event" and "Tool-step limit" in e.get("text", "") for e in events)


def test_web_insert_during_tools_rejected_after_cancel(client, backend, monkeypatch):
    backend._runtime.model = RecallOnceModel()
    _, tool_entered, release_tool = gate_tools(monkeypatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        stream = pool.submit(collect, client, "original")
        try:
            assert tool_entered.wait(5)
            turn_id, sid = backend.active_turn_id(), backend._conversation.current_id
            cancelled = client.post("/api/chat/cancel", json={"turn_id": turn_id})
            assert cancelled.status_code == 200 and cancelled.json()["cancelled"] is True
            rejected = client.post(
                "/api/chat/insert",
                json={"turn_id": turn_id, "session_id": sid, "message": "too late"},
            )
            assert rejected.status_code == 409
            assert rejected.json()["error"]["code"] == "insertion_unavailable"
        finally:
            release_tool.set()
        events = stream.result(timeout=5)
    assert "message_inserted" not in types(events)
    assert backend._conversation.current.user_texts() == ["original"]


def test_web_insert_during_tools_rejected_when_context_does_not_fit(client, backend, monkeypatch):
    model = backend._runtime.model = RecallOnceModel()
    offer_reached, tool_entered, release_tool = gate_tools(monkeypatch, backend._conversation)
    monkeypatch.setattr(backend._runtime.context, "fits_input", lambda *args, **kwargs: False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        stream = pool.submit(collect, client, "original")
        try:
            assert tool_entered.wait(5)
            payload = {
                "turn_id": backend.active_turn_id(),
                "session_id": backend._conversation.current_id,
            }
            pending = pool.submit(
                client.post, "/api/chat/insert", json={**payload, "message": "does not fit"}
            )
            assert offer_reached.wait(5) and not pending.done()
        finally:
            release_tool.set()
        rejected = pending.result(timeout=5)
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "insertion_unavailable"
        assert rejected.json()["error"]["message"] == "The message was not inserted."
        events = stream.result(timeout=5)
    assert "message_inserted" not in types(events)
    assert model.followup[-1]["role"] == "tool"
    assert backend._conversation.current.user_texts() == ["original"]


def test_web_undo_during_generation_returns_saved_text_and_waits_for_rollback(client, backend):
    model = backend._runtime.model = GatedModel()
    with ThreadPoolExecutor(max_workers=2) as pool:
        stream = pool.submit(collect, client, "please undo me")
        try:
            assert model.entered.wait(5)
            session_id = backend._conversation.current_id
            target = backend._conversation.ask_user_message_id
            assert target
            stale = client.post(
                "/api/commands",
                json={
                    "line": "/undo",
                    "session_id": session_id,
                    "expected_message_id": "stale",
                    "confirmed": True,
                },
            ).json()
            assert stale["status"] == "error" and not backend._conversation.undo_requested
            # 普通命令互斥锁已由另一条命令持有。
            # 撤回会在该锁释放前登记取消请求。
            with backend.scheduling.command_lock:
                command = pool.submit(
                    client.post,
                    "/api/commands",
                    json={
                        "line": "/undo",
                        "session_id": session_id,
                        "expected_message_id": target,
                        "confirmed": True,
                    },
                )
                assert backend._conversation.cancel_event.wait(5)
                assert not command.done()
                duplicate = client.post(
                    "/api/commands",
                    json={"line": "/undo", "session_id": session_id, "confirmed": True},
                )
                assert duplicate.json()["status"] == "busy"
        finally:
            model.release.set()
        response = command.result(timeout=5).json()
        assert response["status"] == "ok"
        assert response["data"]["restored"] == "please undo me"
        assert response["session_id"] == session_id
        assert types(stream.result(timeout=5))[-1] == "cancelled"
    assert client.get(f"/api/sessions/{session_id}").json()["items"] == []
    assert backend._conversation.current.user_texts() == []


def test_undo_during_tool_write_reverts_the_completed_write_and_stops_the_next(
    client, backend, monkeypatch
):
    service = backend._service
    arguments = {"text": "保存合成偏好", "topic": "undo-inflight"}
    model = backend._runtime.model = FakeModel(
        [
            AssistantTurn(tool_calls=[ToolCall("review", "memorize", arguments)]),
            decision_turn(
                "write-1",
                after=[
                    ToolCall(
                        "write-2",
                        "correct",
                        {"memory_id": "not-run", "text": "must not execute", "topic": "other"},
                    ),
                ],
            ),
        ]
    )
    entered = threading.Event()
    release = threading.Event()

    def affected():
        return service.store.entries("undo-inflight")

    memorize = service.memorize
    written = threading.Event()

    def gated_write(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        result = memorize(*args, **kwargs)
        if affected():
            written.set()
        return result

    monkeypatch.setattr(service, "memorize", gated_write)
    with ThreadPoolExecutor(max_workers=2) as pool:
        stream = pool.submit(collect, client, "tool undo")
        try:
            assert entered.wait(5)
            session_id = backend._conversation.current_id
            undo = pool.submit(
                client.post,
                "/api/commands",
                json={"line": "/undo", "session_id": session_id, "confirmed": True},
            )
            assert backend._conversation.cancel_event.wait(5)
            assert not undo.done()
        finally:
            release.set()
        response = undo.result(timeout=5).json()
        assert response["status"] == "ok"
        assert response["data"]["restored"] == "tool undo"
        events = stream.result(timeout=5)
    assert written.is_set() and not affected()
    assert model.calls == 2
    assert not any(
        event.get("name") == "correct" for event in events if event["type"] == "tool_start"
    )
    assert backend._conversation.current.user_texts() == []


# 会话删除


def test_shortcut_settings_persist_through_vault_and_validate_conflicts(client):
    assert client.get("/api/settings/shortcuts").json() == {"overrides": {}}
    saved = client.put(
        "/api/settings/shortcuts", json={"overrides": {"sidebar": "alt + shift + b"}}
    )
    assert saved.status_code == 200
    assert saved.json() == {"overrides": {"sidebar": "Alt+Shift+B"}}
    assert client.get("/api/settings/shortcuts").json() == {"overrides": {"sidebar": "Alt+Shift+B"}}
    conflict = client.put("/api/settings/shortcuts", json={"overrides": {"newChat": "Alt+M"}})
    assert conflict.status_code == 422
    assert conflict.json()["error"]["code"] == "invalid_request"
    assert client.put("/api/settings/shortcuts", json={"overrides": {}}).json() == {"overrides": {}}


def test_searches_all_configured_models_and_can_select_a_result_beyond_the_first_page(
    client, backend, monkeypatch
):
    from syvrio.backend.infra.llm.models import SettingsResult

    settings = backend._app_service.settings
    catalog = {
        "custom": [f"fixture-{n:03d}" for n in range(45)],
        "deepseek": ["Chat-New-Model"],
        "spark": [],
    }
    requests = []

    def discover(*, cached_only=False, refresh=False, include_all=False, model_type=None):
        if model_type == "embedding":
            return {"deepseek": ["specialized-fixture"]}
        requests.append((cached_only, refresh, include_all))
        if include_all:
            return {**catalog, "deepseek": [*catalog["deepseek"], "specialized-fixture"]}
        return catalog

    monkeypatch.setattr(settings, "model_catalog", discover)
    selected = []

    def switch(provider, model):
        selected.append((provider, model))
        return SettingsResult(True, "switched")

    monkeypatch.setattr(settings, "apply_model", switch)

    result = client.get("/api/settings/models", params={"q": " new-MODEL "}).json()
    assert [(row["provider"], row["model"]) for row in result["items"]] == [
        ("deepseek", "Chat-New-Model")
    ]
    assert result["unavailable_providers"] == ["spark"] and not selected
    assert requests == [(False, False, False)]
    assert client.get("/api/settings/models", params={"q": "not-present"}).json()["items"] == []
    assert len(client.get("/api/settings/models", params={"refresh": True}).json()["items"]) == 47
    assert requests[-1] == (False, True, False)
    choices = client.post("/api/commands", json={"line": "/model"}).json()["data"]["options"]
    assert len(choices) == 47
    all_models = client.get("/api/settings/models", params={"include_all": True}).json()["items"]
    assert len(all_models) == 48
    assert any(row["model"] == "specialized-fixture" for row in all_models)
    assert requests[-1] == (False, False, True)
    types = client.get("/api/settings/models", params={"model_type": "embedding"}).json()
    assert [row["model"] for row in types["items"]] == ["specialized-fixture"]
    assert client.get("/api/settings/models", params={"model_type": "invalid"}).status_code == 422
    recovered = client.post(
        "/api/commands", json={"line": "/model deepseek/specialized-fixture"}
    ).json()
    assert recovered["status"] == "ok"
    assert selected.pop() == ("deepseek", "specialized-fixture")
    assert ("deepseek", "Chat-New-Model") in [(row["provider"], row["model"]) for row in choices]
    applied = client.post("/api/commands", json={"line": "/model deepseek/Chat-New-Model"}).json()
    assert applied["status"] == "ok" and selected == [("deepseek", "Chat-New-Model")]


def test_archive_then_confirm_permanent_deletion(client, backend):
    store = backend._sessions
    target = store.create()
    store.append(
        target, {"type": "message", "id": "m-1", "role": "user", "content": "original bytes"}
    )
    original = store.load(target.id).records
    url = f"/api/sessions/{target.id}"
    permanent = {"permanent": True, "confirmed": True}
    assert client.delete(url, params=permanent).json()["error"]["code"] == "archive_required"
    for params in ({}, {"confirmed": True}):
        assert client.delete(url, params=params).json() == {
            "session_id": target.id,
            "archived": True,
        }
    assert not store.exists(target.id)
    assert store.load(target.id, archived=True).records == original
    assert client.get(url).status_code == 404
    assert (
        client.get(url, params={"archived": True}).json()["items"][0]["content"] == "original bytes"
    )
    assert target.id not in {row["id"] for row in client.get("/api/sessions").json()["items"]}
    assert target.id in {
        row["id"] for row in client.get("/api/sessions?archived=true").json()["items"]
    }
    assert (
        client.delete(url, params={"permanent": True}).json()["error"]["code"] == "confirm_required"
    )
    assert store.exists(target.id, archived=True)
    assert client.delete(url, params=permanent).json() == {"session_id": target.id, "deleted": True}
    assert not store.exists(target.id, archived=True)


def test_archiving_idle_readers_detaches_each_immediately_and_restores_bytes(client, backend):
    store = backend._sessions
    target = store.create()
    url = f"/api/sessions/{target.id}"
    first, second = ({"X-Syvrio-View": uuid4().hex} for _ in range(2))
    for headers in (first, second):
        assert client.post(url + "/switch", headers=headers).status_code == 200
    original = store.load(target.id).records
    assert client.post(url + "/archive", headers=first).status_code == 200
    for headers in (first, second):
        queue = client.get("/api/chat/queue", headers=headers).json()
        assert queue["session_id"] is None and queue["archived_session_id"] == target.id
    assert client.post(url + "/switch", headers=second).status_code == 404
    assert client.post(url + "/restore", headers=second).status_code == 200
    assert store.load(target.id).records == original
    assert client.post(url + "/switch", headers=first).status_code == 200
    assert client.get("/api/chat/queue", headers=first).json()["session_id"] == target.id
    assert client.get("/api/chat/queue", headers=second).json()["session_id"] is None


def test_cli_archive_and_purge_use_resident_and_require_manual_confirmation(
    client, backend, monkeypatch
):
    from typer.testing import CliRunner

    from syvrio.backend.entries.local.client import ResidentClient
    from syvrio.cli import commands as cli

    class LocalClient:
        def request(self, method, path, **kwargs):
            response = client.request(method, path, **kwargs)
            ResidentClient._check(response)
            return response.json() if response.content else None

    monkeypatch.setattr(cli, "_service", lambda *_: LocalClient())
    store = backend._sessions
    target = store.create()
    runner = CliRunner()
    for flag in ("--archive", "--restore", "--archive"):
        result = runner.invoke(cli.app, ["sessions", flag, target.id])
        assert result.exit_code == 0, result.output
        assert store.exists(target.id, archived=flag == "--archive")
    command = ["sessions", "--delete-permanently", target.id]
    assert runner.invoke(cli.app, command, input="\n").exit_code == 0
    assert store.exists(target.id, archived=True)
    assert runner.invoke(cli.app, command, input="y\n").exit_code == 0
    assert not store.exists(target.id, archived=True)


def test_running_turn_and_its_queue_are_protected_from_another_view(client, backend):
    owner, requester = ({"X-Syvrio-View": uuid4().hex} for _ in range(2))
    model = backend._runtime.model = GatedModel()
    first = client.post("/api/chat?receipt=1", headers=owner, json={"message": "first"}).json()
    sid = first["session_id"]
    try:
        assert model.entered.wait(5)
        queued = client.post(
            "/api/chat?receipt=1", headers=owner, json={"message": "second", "session_id": sid}
        ).json()
        response = client.post(f"/api/sessions/{sid}/archive", headers=requester)
        assert response.status_code == 409 and backend._sessions.exists(sid)
        assert response.json()["error"]["code"] == "session_protected"
    finally:
        model.release.set()
    for turn in (first, queued):
        assert client.get(f"/api/chat/turns/{turn['turn_id']}", headers=owner).status_code == 200
    assert backend._sessions.load(sid).user_texts() == ["first", "second"]


def test_full_tool_history_is_scoped_to_visible_records_and_archive(client, backend):
    store = backend._sessions
    session = store.create()
    content = "工具结果" * 200 + "End of result."
    for row in (
        {"id": "withdrawn", "type": "message", "role": "user", "content": "Withdraw this"},
        {"id": "old", "type": "tool", "content": content},
        {"type": "undo", "message_id": "withdrawn"},
        {"id": "question", "type": "message", "role": "user", "content": "Read this"},
        {"id": "long", "type": "tool", "content": content, "tool_call_id": "call-1"},
    ):
        store.append(session, row)
    base = f"/api/sessions/{session.id}"
    record = client.get(base).json()["items"][-1]
    assert record["tool_call_id"] == "call-1" and record["id"] == "long"
    assert record["tool_content_truncated"] and record["tool_content_length"] == len(content)
    assert record["content"] == content[:300]
    assert client.get(base + "/tools/long").json() == {"content": content}
    for hidden in ("old", "question", "missing"):
        assert client.get(base + "/tools/" + hidden).status_code == 404
    assert client.post(base + "/archive").status_code == 200
    assert client.get(base + "/tools/long").status_code == 404
    assert client.get(base + "/tools/long?archived=true").json() == {"content": content}


def test_pending_evidence_and_chat_search_follow_saved_messages(client, backend):
    store, service = backend._sessions, backend._service
    session = store.create()
    store.rename(session, "Library room")
    for record in (
        {"type": "message", "id": "old", "role": "user", "content": "Withdrawn BLUE-17"},
        {"type": "undo", "message_id": "old"},
        {"type": "message", "id": "src", "role": "user", "content": "Reserved BLUE-17 阅读室"},
        {"type": "tool", "id": "hidden", "content": "hidden BLUE-17"},
        {"type": "assistant", "id": "answer", "content": "Confirmed blue-17"},
    ):
        store.append(session, record)
    fact = service.add(MemoryDraft(text="Related library fact", topic="library"))
    draft = MemoryDraft(text="Review reservation", topic="library")
    item = service.create_pending(
        draft, "Is this correct?", [fact.id], session_id=session.id, message_id="src"
    )
    url = f"/api/pending/{item.id}/evidence"
    evidence = client.get(url).json()
    assert evidence["source"]["title"] == "Library room"
    assert evidence["source"]["content"] == "Reserved BLUE-17 阅读室"
    assert evidence["related"] == [{"id": fact.id, "text": fact.text}]
    search = "/api/sessions/search"
    hits = client.get(search, params={"q": "bLuE-17"}).json()["results"]
    assert [hit["message_id"] for hit in hits] == ["answer", "src"]
    assert client.get(search, params={"q": "library room"}).json()["results"][0]["role"] == "title"
    ctx = f"/api/sessions/{session.id}/messages/src/context"
    assert [m["message_id"] for m in client.get(ctx).json()["messages"]] == ["src", "answer"]
    assert client.get(search, params={"q": ".*"}).json()["results"] == []
    assert client.get(search, params={"q": " "}).status_code == 422
    assert client.post(f"/api/sessions/{session.id}/archive").status_code == 200
    assert client.get(search, params={"q": "blue-17"}).json()["results"] == []
    assert client.get(ctx).status_code == 404
    assert client.get(url).json()["source"]["archived"] is True
    service.reject(item.id)
    assert client.get(url).status_code == 404
    orphan = service.create_pending(draft, "Imported?", [])
    assert client.get(f"/api/pending/{orphan.id}/evidence").json()["state"] == "unrecorded"


def test_archived_message_context_requires_include_archived(client, backend):
    store = backend._sessions
    session = store.create()
    store.rename(session, "Archived source")
    store.append(
        session, {"type": "message", "id": "src", "role": "user", "content": "Saved source"}
    )
    store.append(session, {"type": "assistant", "id": "answer", "content": "Saved answer"})
    ctx = f"/api/sessions/{session.id}/messages/src/context"
    active = client.get(ctx)
    assert active.status_code == 200 and active.json()["archived"] is False
    assert client.post(f"/api/sessions/{session.id}/archive").status_code == 200
    assert client.get(ctx).status_code == 404
    archived = client.get(ctx, params={"include_archived": True})
    assert archived.status_code == 200
    body = archived.json()
    assert body["archived"] is True and body["title"] == "Archived source"
    assert [m["message_id"] for m in body["messages"]] == ["src", "answer"]


def test_permanent_deletion_rechecks_pending_revision_and_saved_memory_sources(client, backend):
    service = backend._runtime.service
    store = backend._sessions
    target, other = store.create(), store.create()
    for session in (target, other):
        store.append(
            session, {"type": "message", "role": "user", "content": "original", "id": "m-src"}
        )

    def draft(session, text):
        return service.create_pending(
            MemoryDraft(text=text, topic="topic"),
            "Check wording?",
            [],
            session_id=session.id,
            message_id="m-src",
        ).id

    first, second = draft(target, "First draft"), draft(target, "Second draft")
    survivor = draft(other, "Other session")
    url = f"/api/sessions/{target.id}"
    assert client.post(url + "/archive").status_code == 200
    before = client.get(url + "/deletion-preview").json()
    assert {row["id"] for row in before["pending"]} == {first, second}
    service.reject(second)
    params = {"confirmed": True, "permanent": True, "pending_revision": before["revision"]}
    refused = client.delete(url, params=params)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "pending_changed"
    assert store.exists(target.id, archived=True) and service.queue.get(first)
    after = client.get(url + "/deletion-preview").json()
    assert after["pending"] == [{"id": first, "text": "First draft"}]
    params["pending_revision"] = after["revision"]
    assert client.delete(url, params=params).status_code == 200
    assert not store.exists(target.id, archived=True) and [
        item.id for item in service.pending()
    ] == [survivor]

    url = f"/api/sessions/{other.id}"
    fact = service.add(
        MemoryDraft(text="Persisted", topic="topic"), session_id=other.id, message_id="m-src"
    )
    assert client.post(url + "/archive").status_code == 200
    for response in (client.get(url + "/deletion-preview"), client.delete(url, params=params)):
        assert (
            response.status_code == 409 and response.json()["error"]["code"] == "session_protected"
        )
    assert (
        service.store.find(fact.id)
        and service.queue.get(survivor)
        and store.exists(other.id, archived=True)
    )


def test_delete_rejects_unknown_traversal_and_cross_site(client):
    assert client.delete("/api/sessions/s-missing", params={"confirmed": "true"}).status_code == 404
    traversal = client.delete("/api/sessions/../vault", params={"confirmed": "true"})
    # 路径规范化后为 /api/vault。仅处理 GET 的单页应用回退会对 DELETE 返回 405，
    # 路径穿越请求始终无法到达会话存储。
    assert traversal.status_code in (404, 405, 422)
    assert (
        client.delete(
            "/api/sessions/s-missing",
            params={"confirmed": "true"},
            headers={"Origin": "https://evil.example"},
        ).status_code
        == 403
    )


def test_an_unrelated_running_turn_does_not_block_archive(backend):
    store = backend._sessions
    target = store.create()
    model, _, streamer, controller = make_gated_client_pair(backend)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(collect, streamer, "first")
        wait_active(backend)
        resp = controller.delete(f"/api/sessions/{target.id}", params={"confirmed": "true"})
        assert resp.status_code == 200 and store.exists(target.id, archived=True)
        model.release.set()
        future.result(timeout=15)


@pytest.mark.parametrize("lane", ["title", "distillation", "context"])
def test_archive_interlocks_with_model_call_and_discards_archived_work(
    client, backend, monkeypatch, lane
):
    from syvrio.backend.modules.memory import MemoryContext
    from syvrio.backend.modules.memory.background import context_fill as context_fill
    from syvrio.backend.modules.memory.background import titles as titles
    from syvrio.backend.modules.memory.repo.inference import source_version
    from syvrio.backend.modules.memory.repo.jobs import enqueue_context_fill

    background, store, service = backend._background, backend._sessions, backend._service
    background.stop()
    target, other = store.create(), store.create()
    store.append(
        target,
        {"type": "message", "id": "m-user", "role": "user", "content": "Synthetic work item"},
    )
    store.append(target, {"type": "assistant", "id": "a-reply", "content": "Synthetic response"})
    entered, release = threading.Event(), threading.Event()
    calls = []

    def model(*args):
        calls.append(lane)
        entered.set()
        assert release.wait(10)
        return result

    key = target.id
    if lane == "title":
        result = "Synthetic title"
        monkeypatch.setattr(titles, "generate", model)
        background.request_title(key)
    elif lane == "distillation":
        result = distillation.Result(memories=[])
        monkeypatch.setattr(distillation, "ask", model)
        background.request_distillation(key)
    else:
        result = MemoryContext()
        fact = service.add(
            MemoryDraft(text="A synthetic fact", topic="topic"), session_id=key, message_id="m-user"
        )
        key = fact.id
        monkeypatch.setattr(context_fill, "ask", model)
        enqueue_context_fill(service.paths, key, source_version(fact))
    path = job_key(service.paths, lane, key)
    from syvrio.backend.modules.memory.repo.jobs import save_job

    original_job = read_job(path)
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(background._step_job, lane, path, threading.Event())
        try:
            assert entered.wait(5)
            denied = client.post(f"/api/sessions/{target.id}/archive")
            assert denied.status_code == 409 and lane in denied.json()["error"]["message"]
            assert client.post(f"/api/sessions/{other.id}/archive").status_code == 200
        finally:
            release.set()
        running.result(timeout=10)
    assert client.post(f"/api/sessions/{target.id}/archive").status_code == 200
    save_job(path, original_job)
    assert background._step_job(lane, path, threading.Event())
    assert not read_job(path) and calls == [lane]


def test_archive_tree_is_outside_recall_source_topic_and_background_inputs(
    client, backend, monkeypatch
):
    from pathlib import Path

    from syvrio.backend.modules.memory.background import dream as dream

    store, service, background = backend._sessions, backend._service, backend._background
    background.stop()
    target = store.create()
    marker = "quartzarchiveprobe"
    store.append(target, {"type": "message", "id": "m-source", "role": "user", "content": marker})
    fact = service.add(
        MemoryDraft(text="Visible fact", topic="topic"), session_id=target.id, message_id="m-source"
    )
    assert service.read_memory_source(fact.id)["message"]["content"] == marker
    assert client.post(f"/api/sessions/{target.id}/archive").status_code == 200
    root = service.paths.vault_dir / "archived"
    moved_fact = service.add(MemoryDraft(text=marker, topic="cold-evidence"))
    assert moved_fact.id in {hit.id for hit in service.recall(marker)}
    with transaction(service.paths) as db:
        db.execute("UPDATE topics SET archived=1 WHERE name=?", (moved_fact.topic,))
    for name in ("memories/general/topic.md", "inferences/idea/i.md", "nested/future-format.jsonl"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(marker)

    open_path = Path.open

    def forbid_archive_read(path, *args, **kwargs):
        assert not path.resolve().is_relative_to(root), path
        return open_path(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", forbid_archive_read)
    assert all(row.id != target.id for row in backend.list_sessions().items)
    assert not store.pending_sessions()
    background._discover(threading.Event())
    assert not read_job(job_key(service.paths, "distillation", target.id))
    with pytest.raises(ValueError, match="unavailable"):
        service.read_memory_source(fact.id)
    assert [entry.id for entry in service.topic_entries("topic")] == [fact.id]
    assert all(marker not in hit.text for hit in service.recall(marker))
    assert not service.topic_entries("cold-evidence")
    assert marker not in str(dream._state(service))


def test_sidebar_orders_by_last_message_not_control_records(client, backend):
    store = backend._sessions
    older, newer = store.create(), store.create()
    store.append(older, user_msg("older message", "m-older", at="2026-11-09T10:00:00+08:00"))
    # 重命名、生成摘要、提炼或撤回都不能让旧会话排到前面。
    store.append(
        older,
        {
            "type": "title",
            "id": "t-older",
            "title": "renamed later",
            "at": "2999-01-01T00:00:00+08:00",
        },
    )
    store.append(newer, user_msg("newer message", "m-newer", at="2026-11-09T12:00:00+08:00"))

    rows = client.get("/api/sessions").json()["items"]
    by_id = {row["id"]: row for row in rows}
    assert by_id[older.id]["updated_at"] == "2998-12-31T16:00:00+00:00"
    assert by_id[older.id]["last_message_at"] == "2026-11-09T02:00:00+00:00"
    assert by_id[newer.id]["last_message_at"] == "2026-11-09T04:00:00+00:00"
    stamps = [row["last_message_at"] for row in rows]
    assert stamps == sorted(stamps, reverse=True)
    assert [row["id"] for row in rows if row["id"] in (older.id, newer.id)] == [newer.id, older.id]


def test_conditional_switch_returns_history_and_reuses_it_after_leaving(
    client, backend, monkeypatch
):
    store = backend._sessions
    first, second = store.create(), store.create()
    store.append(first, {"type": "assistant", "id": "reply", "content": "First answer"})
    url = f"/api/sessions/{first.id}"
    reads, projections = [], []
    load, project = store.load, backend.project_history

    def count_read(path, *, include_reasoning=True, archived=False):
        if path == first.id and include_reasoning:
            reads.append(path)
        return load(path, include_reasoning=include_reasoning)

    def count_projection(session, **kwargs):
        if session.id == first.id:
            projections.append(session.id)
        return project(session, **kwargs)

    monkeypatch.setattr(store, "load", count_read)
    monkeypatch.setattr(backend, "project_history", count_projection)
    first_open = client.post(f"{url}/switch", params={"include_history": True}).json()
    assert first_open["history"] == client.get(url).json()
    assert first_open["history"]["items"][0]["tool_calls"] == []
    assert first_open["history"]["current"] is True
    reader = {"X-Syvrio-View": "55" * 16}
    other = client.get(url, headers=reader, params={"include_version": True})
    assert other.headers["X-Syvrio-History-Version"] == first_open["history_version"]
    assert other.json() == {**first_open["history"], "current": False}
    assert (
        "X-Syvrio-History-Version"
        not in client.get(url, params={"include_version": True, "limit": 1}).headers
    )
    # 切换、分页和上下文占用都不应装载完整的可写工作会话。
    assert client.get("/api/context-usage", params={"session_id": first.id}).json()["used"] > 0
    assert reads == [] and backend._runtime.session is None
    params = {"include_history": True, "known_version": first_open["history_version"]}
    assert client.post(f"/api/sessions/{second.id}/switch").json() == {
        "session_id": second.id,
        "title": second.title(),
    }
    # 离开会话时追加关闭标记，不影响用于显示的历史修订版本。
    assert store.load(first.id).records[-1]["type"] == "closed"
    before = (len(reads), len(projections))
    back = client.post(f"{url}/switch", params=params).json()
    assert back == {**first_open, "history": None}
    assert (len(reads), len(projections)) == before
    store.append_event_transactionally(first, {"type": "distilled", "up_to": "reply"})
    assert client.post(f"{url}/switch", params=params).json() == back


def test_browsing_context_reads_only_replayed_records_and_hydrates_before_edit(
    client, backend, monkeypatch
):
    store = backend._sessions
    first = store.create()
    store.append(first, {"type": "message", "role": "user", "id": "old", "content": "old input"})
    store.append(first, {"type": "assistant", "content": "old answer"})
    covered = len(first.records)
    store.append(
        first,
        {
            "type": "summary",
            "content": "compressed",
            "covered_records": covered,
            "distilled_ids": [],
        },
    )
    store.append(
        first, {"type": "message", "role": "user", "id": "recent", "content": "recent input"}
    )
    expected = backend._conversation.estimate_usage(first)
    original = store.context_history
    captured = []

    def observe(*args, **kwargs):
        summary, history, active = original(*args, **kwargs)
        captured.append(([item["id"] for item in history], summary))
        return summary, history, active

    monkeypatch.setattr(store, "context_history", observe)
    assert client.post(
        f"/api/sessions/{first.id}/switch", params={"include_history": True}
    ).is_success
    for _ in range(2):
        assert (
            client.get("/api/context-usage", params={"session_id": first.id}).json()["used"]
            == expected
        )
    assert captured == [(["recent"], "compressed")]
    assert backend._runtime.session is None and backend._conversation.current_id == first.id
    # 回滚版本号会被下一笔提交复用，事务内估算不能污染共享缓存。
    with pytest.raises(ValueError, match="rollback"), transaction(store.paths):
        store.append(first, {"type": "message", "role": "user", "content": "discarded" * 300})
        transient = backend._conversation.estimate_saved_usage(first.id)
        assert transient > expected
        raise ValueError("rollback")
    assert backend._conversation.estimate_saved_usage(first.id) == expected
    remote = {"type": "message", "role": "user", "id": "outside", "content": "hello"}
    store.append_event_transactionally(first, remote)
    committed = client.get("/api/context-usage", params={"session_id": first.id}).json()["used"]
    assert expected < committed < transient
    assert captured[-1] == (["recent", "outside"], "compressed")
    # 第一次编辑必须以完整会话为基础，保留摘要前的事实与消息。
    assert (
        client.put(f"/api/sessions/{first.id}/title", json={"title": "edited"}).status_code == 204
    )
    assert backend._runtime.current.id == first.id
    assert [item["id"] for item in backend._runtime.current.messages] == [
        "old",
        "recent",
        "outside",
    ]


def test_conditional_switch_uses_committed_history_even_while_bound(client, backend):
    store = backend._sessions
    session = store.create()
    store.append(
        session, {"type": "message", "role": "user", "id": "original", "content": "Original"}
    )
    store.append(
        session,
        {"type": "assistant", "id": "answer", "content": "Answer", "reasoning": {"text": "Before"}},
    )
    url = f"/api/sessions/{session.id}"
    params = {"include_history": True}
    initial = client.post(f"{url}/switch", params=params).json()
    params["known_version"] = initial["history_version"]
    with transaction(store.paths) as db:
        db.execute(
            "UPDATE session_events SET reasoning=? WHERE session_id=? AND message_id='answer'",
            ('{"text":"After"}', session.id),
        )
    changed = client.post(f"{url}/switch", params=params).json()
    assert changed["history_version"] != initial["history_version"]
    assert changed["history"] == client.get(url).json()
    assert changed["history"]["items"][-1]["reasoning"]["text"] == "After"

    # 另一个进程提交撤回和替换操作，未改动常驻服务的 Runtime 对象。
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from pathlib import Path
from syvrio.backend.infra.persistence.paths import SyvrioPaths
from syvrio.backend.modules.sessions.repo.store import SessionStore
vault, runtime, sid = sys.argv[1:]
store = SessionStore(SyvrioPaths(Path(vault), Path(runtime)))
store.append_event_transactionally(store.load(sid), {"type":"undo","message_id":"original"},
                                  {"type":"message","role":"user","id":"new","content":"Edited"})
""",
            str(store.paths.vault_dir),
            str(store.paths.runtime_dir),
            session.id,
        ],
        check=True,
        timeout=10,
    )
    params["known_version"] = changed["history_version"]
    edited = client.post(f"{url}/switch", params=params).json()
    assert edited["history_version"] != changed["history_version"]
    assert edited["history"] == client.get(url).json()
    assert [item["content"] for item in edited["history"]["items"]] == ["Edited"]
    # 从上一次快照到关闭事件之间的真实写入，必须在关闭快捷路径中得到保留。
    params["known_version"] = edited["history_version"]
    store.rename(session, "New title")
    other = store.create()
    assert client.post(f"/api/sessions/{other.id}/switch").is_success
    renamed = client.post(f"{url}/switch", params=params).json()
    assert renamed["history_version"] != edited["history_version"]
    assert renamed["history"]["title"] == renamed["title"] == "New title"


@pytest.mark.parametrize("order", ["history-first", "switch-first", "concurrent"])
def test_history_and_switch_avoid_hydrating_runtime_across_views(
    client, backend, monkeypatch, order
):
    store = backend._sessions
    session = store.create()
    store.append(
        session,
        {
            "type": "assistant",
            "id": "answer",
            "content": "Reply",
            "reasoning": {"text": "Initial reasoning"},
        },
    )
    reads = []
    original = store.load

    def count(path, *, include_reasoning=True, archived=False):
        if include_reasoning and path == session.id:
            reads.append(path)
        return original(path, include_reasoning=include_reasoning)

    monkeypatch.setattr(store, "load", count)
    url = f"/api/sessions/{session.id}"
    history_view = {"X-Syvrio-View": "11" * 16}
    chat_view = {"X-Syvrio-View": "22" * 16}

    def history():
        response = client.get(url, headers=history_view)
        assert response.status_code == 200
        return response.json()["items"]

    def switch():
        assert client.post(f"{url}/switch", headers=chat_view).status_code == 200

    if order == "concurrent":
        with ThreadPoolExecutor(2) as pool:
            opened = pool.submit(switch)
            assert pool.submit(history).result()[0]["content"] == "Reply"
            opened.result()
    elif order == "history-first":
        history()
        switch()
    else:
        switch()
        history()
    assert reads == []
    with transaction(store.paths) as db:
        db.execute(
            "UPDATE session_events SET reasoning=? WHERE session_id=? AND message_id='answer'",
            ('{"text":"Changed reasoning"}', session.id),
        )
    assert history()[0]["reasoning"]["text"] == "Changed reasoning"
    store.append(
        session, {"type": "message", "role": "user", "id": "followup", "content": "Follow-up"}
    )
    assert history()[-1]["id"] == "followup"
    store.append_event_transactionally(session, {"type": "undo", "message_id": "followup"})
    assert [item["id"] for item in history()] == ["answer"]


# 流式传输


def test_stream_events_are_ordered_and_utf8(client, backend):
    backend._runtime.model = FakeModel(
        [AssistantTurn(content="你好，世界 🌍", reasoning_content="先想一步\n再想一步")]
    )
    events = collect(client, "hi")
    order = types(events)
    assert events[0]["type"] == "start" and events[-1]["type"] == "done"
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    # 运行时依次发送思考增量、正文增量和最终思考记录；前端收到首个 content_delta 时折叠思考区。
    assert (
        order.index("reasoning_delta") < order.index("content_delta") < order.index("reasoning_end")
    )
    body = "".join(e["text"] for e in events if e["type"] == "content_delta")
    assert body == events[-1]["text"] == "你好，世界 🌍"
    sid = events[-1]["session_id"]
    history = client.get(f"/api/sessions/{sid}").json()
    reply = next(item for item in history["items"] if item["role"] == "assistant")
    assert reply["content"] == "你好，世界 🌍"
    assert reply["reasoning"]["text"] == "先想一步\n再想一步"


def test_tool_call_rounds_keep_reasoning_phases_apart(client, backend):
    backend._runtime.model = FakeModel(
        [
            AssistantTurn(
                content="",
                reasoning_content="first round",
                tool_calls=[ToolCall(id="call-1", name="recall", arguments={"query": "note"})],
            ),
            AssistantTurn(content="final answer", reasoning_content="second round"),
        ]
    )
    events = collect(client, "check my note")
    assert "tool_start" in types(events)
    assert "tool_end" in types(events)
    # 事件一并携带工具结果，以便客户端立即标记失败，无需等到重载历史。
    tool_end = next(event for event in events if event["type"] == "tool_end")
    assert tool_end["name"] == "recall"
    assert tool_end["ok"] is True
    tool_index = types(events).index("tool_start")
    phases = [event["phase"] for event in events if event["type"] == "reasoning_delta"]
    assert len(phases) == 2 and phases[1] > phases[0]
    assert types(events).index("reasoning_delta") < tool_index
    assert any(
        event["type"] == "reasoning_delta" and event["phase"] == phases[1]
        for event in events[tool_index:]
    )
    assert events[-1]["type"] == "done"
    assert events[-1]["text"] == "final answer"


@pytest.mark.parametrize("wrap_up", [False, True])
def test_reasoning_without_a_final_answer_reports_failure_and_keeps_history(
    client, backend, wrap_up
):
    backend._runtime.config.max_tool_steps = 1
    intermediate = AssistantTurn(
        reasoning_content="tool reasoning",
        tool_calls=[ToolCall(id="lookup", name="recall", arguments={"query": "note"})],
    )
    final = AssistantTurn(content=" ", reasoning_content="reasoning without an answer")
    backend._runtime.model = FakeModel([intermediate, final] if wrap_up else [final])
    events = collect(client, "inspect this")
    assert events[-1]["type"] == "failed" and "no visible answer" in events[-1]["message"]
    assert "done" not in types(events)
    assert ("tool_end" in types(events)) == wrap_up
    sid = events[-1]["session_id"]
    history = client.get(f"/api/sessions/{sid}").json()["items"]
    last = [item for item in history if item["role"] == "assistant"][-1]
    assert last["reasoning"]["text"] == final.reasoning_content
    assert not last["content"].strip()
    backend._runtime.model = FakeModel([AssistantTurn(content="visible answer")])
    assert collect(client, "try again", sid)[-1]["text"] == "visible answer"


def test_tool_failure_is_reported_on_the_stream(client, backend):
    backend._runtime.model = FakeModel(
        [
            AssistantTurn(
                content="",
                reasoning_content="",
                tool_calls=[ToolCall(id="call-1", name="no_such_tool", arguments={})],
            ),
            AssistantTurn(content="done"),
        ]
    )
    events = collect(client, "try something odd")
    ends = [event for event in events if event["type"] == "tool_end"]
    assert ends, "a failed call must still close its tool row"
    assert ends[0]["name"] == "no_such_tool"
    assert ends[0]["ok"] is False


def test_failed_turn_reports_error_and_recovers(client, backend):
    backend._runtime.model = FakeModel([ChatModelError("model unavailable")])
    events = collect(client, "hi")
    assert events[-1]["type"] == "failed"
    assert "model unavailable" in events[-1]["message"]
    assert client.get("/api/health").json()["busy"] is False

    backend._runtime.model = FakeModel([AssistantTurn(content="recovered")])
    assert collect(client, "again", events[-1]["session_id"])[-1]["type"] == "done"


def test_partial_reply_and_failure_reason_survive_refresh_and_follow_turn_undo(client, backend):
    class Interrupted(FakeModel):
        def chat(self, messages, tools, on_delta=None, cancel=None, *, on_reasoning=None):
            on_delta("A partial answer")
            raise ChatModelError("synthetic upstream timeout", code="llm_timeout")

    backend._runtime.model = Interrupted([])
    terminal = collect(client, "synthetic history check")[-1]
    assert terminal["type"] == "failed"
    assert terminal["code"] == "llm_timeout"
    sid = terminal["session_id"]
    history = client.get(f"/api/sessions/{sid}", headers={"X-Syvrio-View": uuid4().hex}).json()[
        "items"
    ]
    assert [row["role"] for row in history] == ["user", "assistant", "error"]
    assert "A partial answer" in history[1]["content"] and history[1]["interrupted"]
    assert history[2]["content"] == "synthetic upstream timeout"
    assert history[2]["code"] == "llm_timeout"
    loaded = backend._sessions.load(sid)
    assert all(record["type"] != "turn_failed" for record in loaded.records_after_summary())
    assert [
        record["message_id"] for record in loaded.records if record["type"] == "turn_failed"
    ] == [history[0]["id"]]
    undone = client.post(
        "/api/commands", json={"line": "/undo", "session_id": sid, "confirmed": True}
    ).json()
    assert undone["status"] == "ok"
    assert client.get(f"/api/sessions/{sid}").json()["items"] == []


# 取消、先进先出队列与断连


def test_cancel_only_the_active_turn(backend):
    model, app, streamer, controller = make_gated_client_pair(backend)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(collect, streamer, "long answer")
        turn_id = wait_active(backend)
        resp = controller.post("/api/chat/cancel", json={"turn_id": turn_id})
        assert resp.status_code == 200 and resp.json()["cancelled"] is True
        # 过期的回合 ID 不能取消任何任务。
        assert (
            controller.post("/api/chat/cancel", json={"turn_id": turn_id + 999}).json()["cancelled"]
            is False
        )
        model.release.set()
        events = future.result(timeout=15)
    assert any(event["type"] == "cancelled" for event in events)
    assert backend.active_turn_id() is None and client_health_idle(app)


def client_health_idle(app):
    return TestClient(app, base_url=BASE_URL).get("/api/health").json()["busy"] is False


def test_second_chat_request_gets_busy_error(backend):
    model, _, streamer, controller = make_gated_client_pair(backend)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(collect, streamer, "first")
        wait_active(backend)
        try:
            assert_error(
                controller.post("/api/chat", json={"message": "second", "session_id": None}),
                409,
                "session_mismatch",
            )
            created = backend._conversation.current_id
            # 重新选中当前活跃会话不会取消或丢弃正在生成的回合。
            reselect = controller.post(f"/api/sessions/{created}/switch")
            assert reselect.status_code == 200 and reselect.json()["session_id"] == created
            assert backend.active_turn_id() is not None
        finally:
            model.release.set()
        assert future.result(timeout=15)[-1]["type"] == "done"
    assert backend.active_turn_id() is None


@pytest.mark.parametrize("explicit_stop", [False, True])
def test_disconnect_keeps_turn_running_until_done_or_explicit_stop(backend, explicit_stop):
    model = GatedModel()
    backend._runtime.model = model

    async def scenario():
        turn = backend.start_turn("hi", None)
        generator = backend.stream(turn)
        await generator.__anext__()
        await generator.aclose()
        try:
            assert backend.active_turn_id() == turn.turn_id
            with pytest.raises(WebError) as mismatch:
                backend.start_turn("second", None)
            assert mismatch.value.code == "session_mismatch"
            if explicit_stop:
                assert backend.cancel(turn.turn_id)
        finally:
            model.release.set()
        assert await asyncio.to_thread(turn.finished.wait, 10)
        await asyncio.sleep(0)
        replay = [frame async for frame in backend.stream(turn)]
        assert any(
            ("event: cancelled" if explicit_stop else "event: done") in frame for frame in replay
        )
        return turn.session_id

    # 无视图绑定的通道在回合结束触发 _retire() 时会清空 current_id，不能与后台线程竞态读取它。
    session_id = asyncio.run(scenario())
    assert backend.active_turn_id() is None
    assert session_id is not None
    history = backend.history(session_id)
    (reply,) = [item for item in history.items if item.role == "assistant"]
    assert reply.interrupted is explicit_stop
    assert "generation stopped by user" not in reply.content
    if not explicit_stop:
        assert reply.content == "partial done"


# 安全检查


@pytest.mark.parametrize(
    ("allowed_hosts", "base_url"),
    [(None, BASE_URL), (["syvrio.local"], "http://syvrio.local:8746")],
)
def test_host_and_origin_are_checked(backend, allowed_hosts, base_url):
    kwargs = {"allowed_hosts": allowed_hosts} if allowed_hosts else {}
    probe = new_client(backend, base_url=base_url, **kwargs)
    assert probe.get("/api/health").status_code == 200
    assert probe.get("/api/health", headers={"Host": "evil.example"}).status_code == 403
    assert (
        probe.post("/api/sessions", headers={"Origin": "https://evil.example"}).status_code == 403
    )
    assert probe.post("/api/sessions", headers={"Origin": base_url}).status_code == 201
    # 代理请求头不能扩大信任范围。
    assert probe.get("/api/health", headers={"X-Forwarded-Host": "evil.example"}).status_code == 200


def test_consistent_error_shape_and_no_stacktrace(backend, monkeypatch):
    # raise_server_exceptions=False 对应 Uvicorn 的实际行为，
    # ServerErrorMiddleware 返回应用的 JSON 响应，服务器继续运行。
    probe = new_client(backend, raise_server_exceptions=False)
    response = probe.get("/api/sessions/no-such-session")
    assert response.status_code == 404
    assert set(response.json()) == {"error"}
    assert set(response.json()["error"]) == {"code", "message"}

    def explode(*args, **kwargs):
        raise RuntimeError("SECRET INTERNAL DETAIL")

    monkeypatch.setattr(backend, "list_sessions", explode)
    failed = probe.get("/api/sessions")
    assert failed.status_code == 500
    assert "SECRET" not in failed.text and "Traceback" not in failed.text


@pytest.mark.parametrize(
    ("method", "path", "payload", "expected"),
    [
        ("POST", "/api/chat", {"message": ""}, (422,)),
        ("POST", "/api/chat", {}, (422,)),
        ("POST", "/api/chat/cancel", {"turn_id": "x"}, (422,)),
        ("GET", "/api/sessions/../vault", None, (404, 422)),
        ("GET", "/api/sessions/s-1/../../x", None, (404, 422)),
        ("GET", "/api/sessions/..", None, (404, 422)),
        ("GET", "/api/sessions/%2e%2e", None, (404, 422)),
        ("GET", f"/api/sessions/{'a' * 200}", None, (404, 422)),
    ],
)
def test_invalid_payload_and_empty_message(client, method, path, payload, expected):
    resp = client.request(method, path, json=payload)
    assert resp.status_code in expected, path
    if resp.status_code == 422 and method == "GET":
        assert resp.json()["error"]["code"] == "invalid_session_id"


def test_client_busy_is_reported(backend, monkeypatch):
    # 打开子视图和未获得租约的服务都不能执行启动恢复。
    monkeypatch.setattr(
        type(backend._sessions), "recover_deletions", lambda _: pytest.fail("unexpected recovery")
    )
    backend.directory._create()

    def denied(*args, **kwargs):
        raise LockTimeout("occupied")

    monkeypatch.setattr(backend._client_lock, "acquire", denied)
    with pytest.raises(WebError) as error:
        WebBackend(service=backend._service).startup()
    assert error.value.code == "client_busy"


# 静态资源


def test_missing_assets_are_reported_explicitly(backend, tmp_path, monkeypatch):
    # 指向空目录，避免本地构建的 static/ 资源影响测试结果。
    monkeypatch.delenv("SYVRIO_WEB_STATIC", raising=False)
    probe = new_client(backend, static_dir=tmp_path / "no-assets")
    assert probe.get("/api/health").json()["static_ready"] is False
    response = probe.get("/")
    assert response.status_code == 503 and response.json()["error"]["code"] == "assets_missing"


def test_static_files_and_spa_fallback(backend, tmp_path):
    from syvrio.clients.web.assets import WebAssets

    static_dir = tmp_path / "static"
    (static_dir / "assets").mkdir(parents=True)
    (static_dir / "index.html").write_text("<html>syvrio</html>", encoding="utf-8")
    (static_dir / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (static_dir / "manifest.webmanifest").write_text('{"name":"Syvrio"}', encoding="utf-8")
    probe = new_client(backend, static_dir=static_dir)
    assert probe.get("/api/health").json()["static_ready"] is True
    assert "syvrio" in probe.get("/").text
    assert "console.log" in probe.get("/assets/app.js").text
    assert probe.get("/some/client/route").status_code == 200
    assert probe.get("/api/unknown").status_code == 404
    manifest = WebAssets(static_dir).serve("manifest.webmanifest")
    assert manifest.status_code == 200 and manifest.media_type == "application/manifest+json"


# 命令并发


def test_long_command_keeps_health_and_dream_status_responsive(backend, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    backend._background.stop()
    real_execute = backend._commands.execute

    def slow_execute(line, *, busy=False, confirmed=False):
        if line.strip() == "/dream run":
            entered.set()
            assert release.wait(timeout=10), "command was never released"
        return real_execute(line, busy=busy, confirmed=confirmed)

    monkeypatch.setattr(backend._commands, "execute", slow_execute)
    app = create_app(backend, autostart=False)
    command_client = TestClient(app, base_url=BASE_URL)
    controller = TestClient(app, base_url=BASE_URL)
    sid = backend._sessions.create().id
    assert controller.post(f"/api/sessions/{sid}/switch").status_code == 200
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            lambda: command_client.post(
                "/api/commands", json={"line": "/dream run", "session_id": sid, "confirmed": True}
            )
        )
        assert entered.wait(timeout=10)
        # 健康检查反映正在执行的命令，且不会阻塞在该命令的锁上。
        assert controller.get("/api/health").json()["busy"] is True
        # 已绑定会话在命令运行期间发送的消息进入队列，不再收到忙碌拒绝，且可随时放弃。
        chat = controller.post("/api/chat?receipt=1", json={"message": "hi", "session_id": sid})
        assert chat.status_code == 202, chat.text
        queued_id = chat.json()["turn_id"]
        waiting = controller.get("/api/chat/queue").json()["waiting"]
        assert [item["turn_id"] for item in waiting] == [queued_id]
        assert controller.delete(f"/api/chat/queue/{queued_id}").status_code == 204
        assert controller.get("/api/chat/queue").json()["waiting"] == []
        # 手工提交占用命令互斥锁时，仍可读取进度。
        status = controller.post("/api/commands", json={"line": "/dream status", "session_id": sid})
        assert status.status_code == 200 and status.json()["data"]["state"] == "idle"
        release.set()
        assert future.result(timeout=10).json()["data"]["state"] == "queued"
    assert backend.scheduling.activity() == (False, None)
    assert backend.active_turn_id() is None


@pytest.mark.parametrize("send_none", [False, True])
def test_chat_rejects_a_stale_session_id(client, backend, send_none):
    current = backend._sessions.create().id
    assert client.post(f"/api/sessions/{current}/switch").status_code == 200
    requested = None if send_none else backend._sessions.create().id
    response = client.post("/api/chat", json={"message": "hi", "session_id": requested})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_mismatch"
    assert backend.active_turn_id() is None and not backend._sessions.load(current).messages


class GatedExtractor:
    def __init__(self, *, fail=False):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0
        self.fail = fail

    def ask(self, service, prompt, payload, schema):
        self.calls += 1
        self.entered.set()
        assert self.release.wait(timeout=10)
        if self.fail:
            raise RuntimeError("synthetic extraction failure")
        return distillation.Result(memories=[])


def seed_distillation(backend):
    session = backend._runtime.ensure_session()
    for index in range(3):
        backend._sessions.append(
            session,
            {"type": "message", "role": "user", "id": f"m-seed-{index}", "content": "synthetic"},
        )
    backend._runtime.config.extract_on_exit = True
    return session


def wait_until(check):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    assert check()


def wait_for_distillation(backend, session):
    path = job_key(backend._service.paths, "distillation", session.id)
    wait_until(lambda: not read_job(path))


@pytest.mark.parametrize("outcome", ["generated", "renamed", "undone", "failure"])
def test_background_title_and_manual_rename_across_views(
    client, backend, monkeypatch, isolate_llm_credentials, outcome
):
    from uuid import uuid4

    from syvrio.backend.modules.memory.background import titles as titles

    entered, release, finished = (threading.Event() for _ in range(3))
    original_process = titles.process
    seen = []
    generated, manual = "道路结冰原因", "完整标题" * 19 + "保留结尾"
    question, answer = "道路为什么会结冰？", "路面温度低于冰点时，水会凝固。"

    def ask(service, prompt, payload, schema, *, api_key, fast):
        assert api_key == "synthetic"
        assert fast is True
        seen.append(payload)
        entered.set()
        assert release.wait(10)
        if outcome == "failure":
            raise ValueError("Invalid title response")
        return schema(title=generated)

    def run_job(*args):
        try:
            return original_process(*args)
        finally:
            finished.set()

    isolate_llm_credentials[backend._service.config.llm.api_key_env] = "synthetic"
    monkeypatch.setattr(titles, "ask", ask)
    monkeypatch.setattr(titles, "process", run_job)
    backend._runtime.model = FakeModel([AssistantTurn(content=answer, reasoning_content="private")])
    try:
        events = collect(client, question)
        assert events[-1]["type"] == "done" and entered.wait(5)
        sid = events[-1]["session_id"]
        other = {"X-Syvrio-View": str(uuid4())}
        row = client.get("/api/sessions", headers=other).json()["items"][0]
        assert row["id"] == sid and row["title"] == "Untitled session" and row["title_pending"]
        if outcome == "renamed":
            result = client.put(f"/api/sessions/{sid}/title", json={"title": manual}, headers=other)
            assert result.status_code == 204
            assert not client.get("/api/sessions").json()["items"][0]["title_pending"]
        elif outcome == "undone":
            result = client.post(
                "/api/commands", json={"line": "/undo", "session_id": sid, "confirmed": True}
            )
            assert result.json()["status"] == "ok"
    finally:
        release.set()
    assert finished.wait(5)
    expected = {"generated": generated, "renamed": manual}.get(outcome, "Untitled session")
    row = client.get("/api/sessions").json()["items"][0]
    assert row["title"] == expected and not row["title_pending"]
    assert backend._runtime.current.title() == backend._sessions.load(sid).title() == expected
    assert seen == [{"question": question, "answer": answer}]


@pytest.mark.parametrize("entry", ["create", "switch", "command"])
def test_navigation_and_chat_finish_while_distillation_waits(client, backend, entry, monkeypatch):
    session = seed_distillation(backend)
    target = backend._sessions.create()
    extractor = GatedExtractor()
    monkeypatch.setattr(distillation, "ask", extractor.ask)
    try:
        if entry == "create":
            assert client.post("/api/sessions").status_code == 201
        elif entry == "switch":
            assert client.post(f"/api/sessions/{target.id}/switch").status_code == 200
        else:
            response = client.post("/api/commands", json={"line": "/new", "session_id": session.id})
            assert response.json()["intent"] == "new_session"
        assert extractor.entered.wait(timeout=3)
        assert client.get("/api/health").json()["busy"] is False
        assert client.post(f"/api/sessions/{target.id}/switch").status_code == 200
        assert client.post("/api/sessions").status_code == 201
        assert "done" in types(collect(client, "synthetic next conversation"))
        assert extractor.calls == 1
    finally:
        extractor.release.set()
    wait_for_distillation(backend, session)
    loaded = backend._sessions.load(session.id)
    assert loaded.user_texts_after_distilled() == []
    assert [row["up_to"] for row in loaded.records if row["type"] == "distilled"] == [
        "m-seed-0",
        "m-seed-1",
        "m-seed-2",
    ]
    assert extractor.calls >= 3


def test_background_does_not_publish_stale_snapshot_after_resuming(client, backend, monkeypatch):
    session = seed_distillation(backend)
    extractor = GatedExtractor()
    monkeypatch.setattr(distillation, "ask", extractor.ask)
    try:
        assert client.post("/api/sessions").status_code == 201
        assert extractor.entered.wait(timeout=3)
        assert client.post(f"/api/sessions/{session.id}/switch").status_code == 200
        assert "done" in types(collect(client, "new synthetic message", session.id))
    finally:
        extractor.release.set()
    wait_for_distillation(backend, session)
    assert [
        row["content"] for row in backend._sessions.load(session.id).undistilled_messages()
    ] == ["new synthetic message"]
    assert client.post("/api/sessions").status_code == 201
    wait_for_distillation(backend, session)
    loaded = backend._sessions.load(session.id)
    assert not loaded.undistilled_messages()
    assert [row["up_to"] for row in loaded.records if row["type"] == "distilled"] == [
        "m-seed-0",
        "m-seed-1",
        "m-seed-2",
        loaded.last_user_message_id(),
    ]


def test_background_failure_leaves_a_retryable_job(client, backend, monkeypatch):
    session = seed_distillation(backend)
    extractor = GatedExtractor(fail=True)
    monkeypatch.setattr(distillation, "ask", extractor.ask)
    extractor.release.set()
    assert client.post("/api/sessions").status_code == 201
    path = job_key(backend._service.paths, "distillation", session.id)
    wait_until(lambda: (read_job(path) or {}).get("failures"))
    assert len(backend._sessions.load(session.id).undistilled_messages()) == 3
    extractor.fail = False
    wait_for_distillation(backend, session)
    assert not backend._sessions.load(session.id).undistilled_messages()


def test_shutdown_stops_background_publication_and_keeps_client_lock(client, backend, monkeypatch):
    session = seed_distillation(backend)
    extractor = GatedExtractor()
    monkeypatch.setattr(distillation, "ask", extractor.ask)
    assert client.post("/api/sessions").status_code == 201
    try:
        assert extractor.entered.wait(timeout=3)

        stop = backend._background._stop

        def release_on_shutdown():
            assert stop.wait(timeout=5)
            assert backend._client_lock.runtime_lock.locked
            assert client.post("/api/sessions").status_code == 503
            extractor.release.set()

        with ThreadPoolExecutor() as pool:
            future = pool.submit(release_on_shutdown)
            backend.shutdown()
            future.result(timeout=5)
    finally:
        extractor.release.set()
    assert not backend._client_lock.runtime_lock.locked
    assert len(backend._sessions.load(session.id).undistilled_messages()) == 3


def test_new_backend_resumes_jobs_after_shutdown(backend, monkeypatch):
    session = seed_distillation(backend)
    extractor = GatedExtractor()
    monkeypatch.setattr(distillation, "ask", extractor.ask)
    backend._conversation.switch(None)
    assert extractor.entered.wait(5)
    stop = backend._background._stop

    def release_after_stop():
        assert stop.wait(5)
        extractor.release.set()

    with ThreadPoolExecutor() as pool:
        releasing = pool.submit(release_after_stop)
        backend.shutdown()
        releasing.result(5)
    assert len(backend._sessions.load(session.id).undistilled_messages()) == 3
    successor = WebBackend(service=backend._service)
    try:
        successor.startup()
        wait_for_distillation(successor, session)
        assert not successor._sessions.load(session.id).undistilled_messages()
    finally:
        successor.shutdown()


def test_empty_view_accepts_first_message_after_new_and_refresh(client, backend):
    previous = collect(client, "synthetic first")[-1]["session_id"]
    assert previous
    response = client.post("/api/commands", json={"line": "/new", "session_id": previous})
    assert response.json()["status"] == "ok"
    assert not any(row["current"] for row in client.get("/api/sessions").json()["items"])
    fresh = collect(client, "synthetic after refresh", None)[-1]["session_id"]
    assert fresh and fresh != previous
    assert [row["content"] for row in backend._sessions.load(fresh).messages] == [
        "synthetic after refresh"
    ]


def test_targeted_edit_checks_uploads_and_replays_only_same_submission(client, backend):
    events = collect(client, "original")
    session = backend._conversation.current_id
    original = saved_message_id(events)
    path = f"/api/chat/attachments?receipt=1&replace={original}"
    fields = {"message": "replacement", "session_id": session}

    def submit(contents=b"first"):
        return client.post(path, data=fields, files={"files": ("note.txt", contents)})

    invalid = client.post(path, data=fields, files={"files": ("bad.png", b"not an image")})
    assert invalid.status_code == 422
    slash = client.post(
        f"/api/chat?replace={original}", json={"session_id": session, "message": "/new"}
    )
    assert slash.status_code == 422
    assert backend._conversation.current.user_texts() == ["original"]

    response = submit()
    assert response.status_code == 202, response.text
    receipt = response.json()
    assert client.get(f"/api/chat/turns/{receipt['turn_id']}").status_code == 200
    # 回执丢失后，即使用重新暂存的文件重试也应返回原有回合。
    assert submit().json()["turn_id"] == receipt["turn_id"]
    assert submit(b"changed bytes").status_code == 409
    assert backend._runtime.model.calls == 2
    assert backend._conversation.current.user_texts() == ["replacement"]
    assert not list((backend._service.paths.attachments_dir / ".incoming").glob("*"))


def test_retry_edit_after_worker_launch_failure_cannot_roll_back_another_message(
    client, backend, monkeypatch
):
    def target(text):
        return saved_message_id(collect(client, text, backend._conversation.current_id))

    def fail_start(*args):
        raise RuntimeError("worker unavailable")

    for intervening_turn in (False, True):
        original = target("original")
        session = backend._conversation.current_id
        path = f"/api/chat?replace={original}&receipt=1"
        body = {"message": "replacement", "session_id": session}
        history = f"/api/sessions/{session}"
        before = client.get(history).json()["items"]
        with monkeypatch.context() as patch:
            patch.setattr(backend.scheduling, "_launch", fail_start)
            failed = client.post(path, json=body)
            assert failed.status_code == 503
            assert failed.json()["error"]["code"] == "edit_not_sent"
        assert client.get(history).json()["items"] == before
        if intervening_turn:
            target("another turn")
            assert client.post(path, json=body).status_code == 409
            assert backend._conversation.current.user_texts()[-1] == "another turn"
        else:
            accepted = client.post(path, json=body)
            assert accepted.status_code == 202, accepted.text
            client.get(f"/api/chat/turns/{accepted.json()['turn_id']}")
            assert backend._conversation.current.user_texts() == ["replacement"]


@pytest.mark.parametrize("worker_fails", [False, True])
def test_edit_of_active_turn_preserves_its_partial_reply_and_queue_until_accepted(
    client, backend, monkeypatch, worker_fails
):
    model = backend._runtime.model = GatedModel()
    original = client.post("/api/chat?receipt=1", json={"message": "original"}).json()
    session = original["session_id"]
    assert model.entered.wait(5)
    target = backend._conversation.ask_user_message_id
    assert target
    waiting = client.post(
        "/api/chat?receipt=1", json={"message": "waiting", "session_id": session}
    ).json()
    body = {"message": "replacement", "session_id": session}
    path = f"/api/chat?receipt=1&replace={target}"
    start = threading.Thread.start

    def fail_worker(thread):
        if thread.name.startswith("syvrio-turn-"):
            raise RuntimeError("synthetic worker startup failure")
        return start(thread)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
        if worker_fails:
            patch.setattr(threading.Thread, "start", fail_worker)
        replace = pool.submit(client.post, path, json=body)
        try:
            assert backend._conversation.cancel_event.wait(5)
            competing = client.post(
                "/api/chat?receipt=1", json={"message": "interloper", "session_id": session}
            )
            assert competing.status_code == 409
            assert client.get("/api/health").status_code == 200
        finally:
            model.release.set()
        result = replace.result(timeout=5)
    if worker_fails:
        assert result.status_code == 503 and result.json()["error"]["code"] == "edit_not_sent"
        retained = client.get(f"/api/sessions/{session}").json()["items"]
        assert [item["content"] for item in retained if item["role"] == "user"] == ["original"]
        assert retained[-1]["interrupted"] and "partial" in retained[-1]["content"]
        queue = client.get("/api/chat/queue").json()
        assert queue["active"] is None and queue["paused"]
        assert session not in queue["replying_session_ids"]
        assert [item["turn_id"] for item in queue["waiting"]] == [waiting["turn_id"]]
        result = client.post(path, json=body)
    assert result.status_code == 202, result.text
    assert client.get(f"/api/chat/turns/{waiting['turn_id']}").status_code == 200
    assert backend._conversation.current.user_texts() == ["replacement", "waiting"]


def test_targeted_edit_from_another_view_and_after_receipt_eviction_is_stale(client, backend):
    events = collect(client, "original")
    session = backend._conversation.current_id
    target = saved_message_id(events)
    path = f"/api/chat?receipt=1&replace={target}"
    body = {"message": "replacement", "session_id": session}
    headers = {"X-Syvrio-View": "9c6a32bb-7d49-42d9-8652-68c11289f008"}
    assert client.post(f"/api/sessions/{session}/switch", headers=headers).status_code == 200
    receipt = client.post(path, json=body).json()
    client.get(f"/api/chat/turns/{receipt['turn_id']}")
    assert client.post(path, json=body, headers=headers).status_code == 409
    for index in range(10):
        collect(client, f"later {index}", session)
    assert client.post(path, json=body).status_code == 409
    assert backend._runtime.model.calls == 12
    assert backend._conversation.current.user_texts() == [
        "replacement",
        *(f"later {i}" for i in range(10)),
    ]


@pytest.mark.parametrize("failure", ["bind", "write", "after_write"])
def test_edit_waits_for_the_user_record_before_returning_a_receipt(
    client, backend, monkeypatch, failure
):
    from syvrio.backend.infra.persistence import attachments

    first = client.post(
        "/api/chat/attachments?receipt=1",
        data={"message": "original"},
        files={"files": ("original.txt", b"original file")},
    ).json()
    assert client.get(f"/api/chat/turns/{first['turn_id']}").status_code == 200
    session = backend._conversation.current_id
    history = f"/api/sessions/{session}"
    before = client.get(history).json()["items"]
    target = before[0]["id"]
    download = f"{history}/messages/{target}/attachments/{before[0]['attachments'][0]['id']}"
    path = f"/api/chat/attachments?receipt=1&replace={target}"
    fields = {"message": "replacement", "session_id": session}
    files = {"files": ("note.txt", b"retain me")}
    store = backend._sessions
    original = store.load(session).records
    append = store._insert

    def fail_write(db, sid, record):
        if sid == session and record.get("content") == "replacement":
            if failure == "after_write":
                append(db, sid, record)
            raise OSError("synthetic storage failure")
        return append(db, sid, record)

    def fail_bind(*args):
        raise OSError("synthetic attachment failure")

    with monkeypatch.context() as patch:
        if failure == "bind":
            patch.setattr(attachments, "publish", fail_bind)
        else:
            patch.setattr(store, "_insert", fail_write)
        response = client.post(path, data=fields, files=files)
        assert response.status_code == 503, response.text
        assert response.json()["error"]["code"] == "edit_not_sent"
    assert client.get(history).json()["items"] == before
    assert store.load(session).records == original
    assert backend._conversation.current.user_texts() == ["original"]
    assert client.get(download).content == b"original file"
    assert len(rows(backend._service.paths, "attachments")) == 1
    assert not list((backend._service.paths.attachments_dir / ".incoming").iterdir())
    response = client.post(path, data=fields, files=files)
    assert response.status_code == 202, response.text
    assert response.json()["message_id"]
    assert backend._conversation.current.user_texts() == ["replacement"]
    assert not list((backend._service.paths.attachments_dir / ".incoming").glob("*"))


@pytest.mark.parametrize("foreign_write", [False, True])
def test_failed_edit_preserves_the_original_tool_writes(
    client, backend, monkeypatch, foreign_write
):

    service = backend._service
    args = {"text": "合成书签使用蓝色", "topic": "synthetic-bookmarks"}
    model = backend._runtime.model = FakeModel(
        [
            AssistantTurn(tool_calls=[ToolCall("review", "memorize", args)]),
            decision_turn("apply"),
            AssistantTurn(content="original reply"),
        ]
    )
    events = collect(client, "synthetic bookmarks")
    sid = events[-1]["session_id"]
    target = saved_message_id(events)
    affected = service.store.entries(args["topic"])[0]
    assert affected.text == args["text"]
    if foreign_write:
        service.deprecate(affected.id)
    store = backend._sessions
    before = {
        k: rows(service.paths, k) for k in ("memories", "undo_effects", "audit", "session_events")
    }
    path = f"/api/chat?receipt=1&replace={target}"
    body = {"session_id": sid, "message": "replacement"}
    append = store._insert

    def fail_after_publish(db, key, record):
        append(db, key, record)
        if key == sid:
            assert not service.store.find(affected.id)
            raise OSError("synthetic write failure")

    with monkeypatch.context() as patch:
        if not foreign_write:
            patch.setattr(store, "_insert", fail_after_publish)
        response = client.post(path, json=body)
    assert response.status_code == (409 if foreign_write else 503), response.text
    assert response.json()["error"]["code"] == (
        "edit_conflict" if foreign_write else "edit_not_sent"
    )
    assert all(rows(service.paths, k) == expected for k, expected in before.items())
    assert client.get(f"/api/sessions/{sid}").json()["items"][-1]["content"] == "original reply"
    assert model.calls == 3
    if not foreign_write:
        accepted = client.post(path, json=body)
        assert accepted.status_code == 202
        client.get(f"/api/chat/turns/{accepted.json()['turn_id']}")
        assert not service.store.find(affected.id)
        assert client.post(path, json=body).json()["turn_id"] == accepted.json()["turn_id"]
        assert model.calls == 4


def test_history_refresh_during_a_failed_edit_sees_the_committed_exchange(
    client, backend, monkeypatch
):

    events = collect(client, "original")
    sid = events[-1]["session_id"]
    target = saved_message_id(events)
    history_path = f"/api/sessions/{sid}"
    original = client.get(history_path).json()["items"]
    store = backend._sessions
    published, reading, fail = threading.Event(), threading.Event(), threading.Event()
    append, history = store._insert, backend.history

    def delay_failure(db, key, record):
        append(db, key, record)
        if key == sid:
            published.set()
            assert fail.wait(5)
            raise OSError("synthetic failure before commit")

    def refresh(*args, **kwargs):
        reading.set()
        return history(*args, **kwargs)

    monkeypatch.setattr(store, "_insert", delay_failure)
    monkeypatch.setattr(backend, "history", refresh)
    with ThreadPoolExecutor(2) as pool:
        edit = pool.submit(
            client.post,
            f"/api/chat?receipt=1&replace={target}",
            json={"session_id": sid, "message": "replacement"},
        )
        try:
            assert published.wait(5)
            reader = pool.submit(client.get, history_path)
            assert reading.wait(5)
            # The reader may finish immediately with the prior committed snapshot.
            if reader.done():
                assert reader.result().json()["items"] == original
        finally:
            fail.set()
        assert edit.result(5).status_code == 503
        assert reader.result(5).json()["items"] == original


def test_reloaded_view_can_recover_only_matching_edit_token_session_and_payload(client, backend):
    import httpx

    from syvrio.clients.web.gateway import create_gateway

    events = collect(client, "original")
    target = saved_message_id(events)
    session = backend._conversation.current_id
    token = {"X-Syvrio-Edit": "e" * 32}
    after_reload = {"X-Syvrio-View": "ad39884c-901c-4110-ad0f-7b5cb14befcf"}
    path = f"/api/chat?receipt=1&replace={target}"
    body = {"session_id": session, "message": "revised"}
    gateway = create_gateway(BASE_URL, "127.0.0.1")
    with TestClient(gateway, base_url=BASE_URL) as browser:
        upstream = httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app))
        gateway.state.client = upstream
        try:
            receipt = browser.post(path, json=body, headers=token).json()
            assert (
                browser.post(f"/api/sessions/{session}/switch", headers=after_reload).status_code
                == 200
            )
            assert browser.post(path, json=body, headers=after_reload).status_code == 409
            assert (
                browser.post(
                    path, json={**body, "message": "different"}, headers=after_reload | token
                ).status_code
                == 409
            )
            replay = browser.post(path, json=body, headers=after_reload | token)
            assert replay.status_code == 202, replay.text
            assert replay.json()["turn_id"] == receipt["turn_id"]
            browser.get(f"/api/chat/turns/{receipt['turn_id']}")
        finally:
            browser.portal.call(upstream.aclose)
    assert backend._runtime.model.calls == 2


def test_queued_turn_can_be_edited_and_promoted_to_mid_turn_insertion(client, backend):
    model = RecallOnceModel(gate=True)
    backend._runtime.model = model
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(collect, client, "first")
        try:
            assert model.entered.wait(timeout=10)
            session_id = backend._conversation.current_id
            queued = client.post(
                "/api/chat?receipt=1", json={"session_id": session_id, "message": "draft queued"}
            )
            assert queued.status_code == 202
            queued_turn_id = queued.json()["turn_id"]
            edited = client.patch(
                f"/api/chat/queue/{queued_turn_id}", json={"message": "promoted edit"}
            )
            assert edited.status_code == 200 and edited.json()["text"] == "promoted edit"
            # 空内容或斜杠命令不允许写入排队编辑。
            assert (
                client.patch(
                    f"/api/chat/queue/{queued_turn_id}", json={"message": "/new"}
                ).status_code
                == 422
            )
            offered = threading.Event()
            real_insert = backend._conversation.insert_message

            def track_insert(turn_id, text):
                req = real_insert(turn_id, text)
                offered.set()
                return req

            backend._conversation.insert_message = track_insert
            promote = pool.submit(client.post, f"/api/chat/queue/{queued_turn_id}/insert")
            assert offered.wait(timeout=10)
        finally:
            model.release.set()
        assert promote.result(timeout=10).status_code == 204
        first.result(timeout=10)

    assert any("promoted edit" in str(m.get("content", "")) for m in model.followup)
    assert client.get("/api/chat/queue").json()["waiting"] == []
    assert (
        client.patch(f"/api/chat/queue/{queued_turn_id}", json={"message": "late"}).status_code
        == 409
    )


def test_multiple_queued_messages_merge_into_single_next_turn(client, backend):
    seen_calls: list[list[str]] = []

    class RecordingGatedModel(GatedModel):
        def chat(self, messages, tools, on_delta=None, cancel=None, *, on_reasoning=None):
            seen_calls.append([str(m["content"]) for m in messages if m.get("role") == "user"])
            return super().chat(messages, tools, on_delta=on_delta, cancel=cancel)

    model = RecordingGatedModel()
    backend._runtime.model = model
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(collect, client, "initial")
        try:
            assert model.entered.wait(timeout=10)
            sid = backend._conversation.current_id
            q1 = client.post(
                "/api/chat?receipt=1",
                json={"session_id": sid, "message": "queued one", "submission_id": "a" * 32},
            ).json()
            q2 = client.post(
                "/api/chat?receipt=1",
                json={"session_id": sid, "message": "queued two", "submission_id": "b" * 32},
            ).json()
            q3 = client.post(
                "/api/chat?receipt=1",
                json={"session_id": sid, "message": "queued three", "submission_id": "c" * 32},
            ).json()
            assert [
                item["turn_id"] for item in client.get("/api/chat/queue").json()["waiting"]
            ] == [
                q1["turn_id"],
                q2["turn_id"],
                q3["turn_id"],
            ]
        finally:
            model.release.set()
        first.result(timeout=10)
        for receipt in (q1, q2, q3):
            assert backend.scheduling.registry.get(receipt["turn_id"], sid).finished.wait(10)

    # 三条排队消息在同一回合内一次送给模型，但各自作为独立用户气泡落盘与展示，不拼成同一条气泡。
    assert len(seen_calls) == 2
    assert [msg.splitlines()[-1] for msg in seen_calls[1][-3:]] == [
        "queued one",
        "queued two",
        "queued three",
    ]
    assert backend._conversation.current.user_texts() == [
        "initial",
        "queued one",
        "queued two",
        "queued three",
    ]
    assert client.get("/api/chat/queue").json()["waiting"] == []
    # 每条排队消息的提交编号各自完成送达登记，重复重试直接返回原已送达回合，不会再次入队。
    retry_q2 = client.post(
        "/api/chat?receipt=1",
        json={"session_id": sid, "message": "queued two", "submission_id": "b" * 32},
    )
    assert retry_q2.status_code == 202 and retry_q2.json()["turn_id"] == q2["turn_id"]
    assert len(seen_calls) == 2
    undo = client.post("/api/commands", json={"line": "/undo", "confirmed": True}).json()
    assert undo["data"]["restored"] == "queued one\n\nqueued two\n\nqueued three"


def test_cancelling_turn_returns_pending_inserts_to_paused_queue_and_resume_sends_merged(
    client, backend
):
    seen_inputs: list[str] = []

    class RecordingGatedModel(GatedModel):
        def chat(self, messages, tools, on_delta=None, cancel=None, *, on_reasoning=None):
            seen_inputs.append(str(messages[-1]["content"]))
            return super().chat(messages, tools, on_delta=on_delta, cancel=cancel)

    model = RecordingGatedModel()
    backend._runtime.model = model
    with ThreadPoolExecutor(max_workers=4) as pool:
        first = pool.submit(collect, client, "initial")
        try:
            assert model.entered.wait(timeout=10)
            sid = backend._conversation.current_id
            turn_id = backend.active_turn_id()
            ins1 = pool.submit(
                client.post,
                "/api/chat/insert",
                json={"turn_id": turn_id, "session_id": sid, "message": "pending A"},
            )
            deadline = time.monotonic() + 5
            while (
                backend._conversation._insertion is None
                or len(backend._conversation._insertion._pending) < 1
            ) and time.monotonic() < deadline:
                time.sleep(0.02)
            ins2 = pool.submit(
                client.post,
                "/api/chat/insert",
                json={"turn_id": turn_id, "session_id": sid, "message": "pending B"},
            )
            deadline = time.monotonic() + 5
            while (
                backend._conversation._insertion is None
                or len(backend._conversation._insertion._pending) < 2
            ) and time.monotonic() < deadline:
                time.sleep(0.02)
            assert len(backend._conversation._insertion._pending) == 2

            cancel = client.post("/api/chat/cancel", json={"turn_id": turn_id})
            assert cancel.status_code == 200 and cancel.json()["cancelled"] is True
        finally:
            model.release.set()

        assert ins1.result(timeout=10).status_code == 202
        assert ins2.result(timeout=10).status_code == 202
        events = first.result(timeout=10)

    assert events[-1]["type"] == "cancelled"
    qstate = client.get("/api/chat/queue").json()
    assert qstate["paused"] is True
    assert [item["text"] for item in qstate["waiting"]] == ["pending A", "pending B"]
    assert len(seen_inputs) == 1

    # 也支持在暂停态下单独手动发送队列中的某一条，其余仍保留在暂停队列。
    manual = client.post(f"/api/chat/queue/{qstate['waiting'][0]['turn_id']}/insert")
    assert manual.status_code == 204
    assert backend.scheduling.registry.get(qstate["waiting"][0]["turn_id"], sid).finished.wait(10)
    after_manual = client.get("/api/chat/queue").json()
    assert after_manual["paused"] is True
    assert [item["text"] for item in after_manual["waiting"]] == ["pending B"]
    assert len(seen_inputs) == 2
    assert seen_inputs[1].endswith("\npending A")

    # 点击恢复后，剩余暂停队列的消息发给模型。
    resumed = client.post("/api/chat/queue/resume")
    assert resumed.status_code == 200
    assert resumed.json()["paused"] is False
    for item in after_manual["waiting"]:
        assert backend.scheduling.registry.get(item["turn_id"], sid).finished.wait(10)
    assert len(seen_inputs) == 3
    assert seen_inputs[2].endswith("\npending B")
    assert backend._conversation.current.user_texts() == ["initial", "pending A", "pending B"]


def test_pin_and_unpin_session_api(client, backend):
    store = backend._sessions
    first, second = store.create(), store.create()
    store.append(first, user_msg("older", "m1", at="2026-12-01T00:00:01+00:00"))
    store.append(second, user_msg("newer", "m2", at="2026-12-01T00:00:02+00:00"))

    pinned = client.post(f"/api/sessions/{first.id}/pin")
    assert pinned.status_code == 200
    body = pinned.json()
    assert body["session_id"] == first.id and body["pinned"] is True and body["pinned_at"]
    items = client.get("/api/sessions").json()["items"]
    assert [r["id"] for r in items[:2]] == [first.id, second.id]
    assert items[0]["pinned_at"] == body["pinned_at"] and items[1]["pinned_at"] == ""

    unpinned = client.post(f"/api/sessions/{first.id}/unpin")
    assert unpinned.status_code == 200
    assert unpinned.json() == {"session_id": first.id, "pinned": False, "pinned_at": ""}
    assert [r["id"] for r in client.get("/api/sessions").json()["items"][:2]] == [
        second.id,
        first.id,
    ]
    assert client.post(f"/api/sessions/{first.id}/pin").status_code == 200
    assert client.post(f"/api/sessions/{first.id}/archive").status_code == 200
    assert client.post(f"/api/sessions/{first.id}/pin").status_code == 404
    assert client.post("/api/sessions/s-missing/pin").status_code == 404


def test_followup_turn_receives_previous_turn_image_and_fails_on_non_vision_model(
    client, backend, monkeypatch
):
    data = png_bytes("red")
    expected_url = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    seen_histories: list[list[dict]] = []

    class RecordingModel(FakeModel):
        def chat(self, messages, tools, **kwargs):
            seen_histories.append(messages)
            return AssistantTurn(content=f"reply {len(seen_histories)}")

    backend._runtime.model = RecordingModel([])
    first = client.post(
        "/api/chat/attachments",
        data={"message": "What is in this screenshot?"},
        files=[("files", ("beans.png", data))],
    )
    first_events = parse_sse(first.text)
    assert first.status_code == 200 and first_events[-1]["type"] == "done"
    sid = first_events[-1]["session_id"]

    followup = client.post(
        "/api/chat", json={"message": "Recommend one from the image", "session_id": sid}
    )
    followup_events = parse_sse(followup.text)
    assert followup.status_code == 200 and followup_events[-1]["type"] == "done"
    assert len(seen_histories) == 2

    # 第二轮纯文本追问时，模型收到的历史里仍包含第一轮的原始图片。
    historical_user = next(
        msg
        for msg in seen_histories[1]
        if msg["role"] == "user" and isinstance(msg.get("content"), list)
    )
    assert any(
        part.get("image_url", {}).get("url") == expected_url for part in historical_user["content"]
    )
    # 缓存的 last_plan 不保留图片字节。
    assert all(
        not isinstance(msg.get("content"), list) for msg in backend._runtime.last_plan.messages
    )

    # 切到不支持看图的模型时，直接返回失败，不做降级。
    monkeypatch.setattr(
        "syvrio.backend.infra.llm.catalog.model_metadata", lambda _: {"supports_vision": False}
    )
    backend._runtime.model = LiteLLMChatModel(
        LLMConfig(provider="custom", model="text-only", api_key_env="SYVRIO_WEB_TEST_KEY")
    )
    rejected = client.post(
        "/api/chat", json={"message": "Another question about the image", "session_id": sid}
    )
    rejected_events = parse_sse(rejected.text)
    assert rejected.status_code == 200 and rejected_events[-1]["type"] == "failed"
    assert "cannot handle the attached input" in rejected_events[-1]["message"].lower()


def test_topic_update_merge_and_memory_topic_change_api(client, backend):
    first = backend._service.note("喜欢塞尔达", topic="entertainment/games")
    second = backend._service.note("买了手柄", topic="general/devices")
    base = {"topic": "entertainment/games", "title": "游戏", "category": ""}
    assert (
        client.put(
            "/api/topics", json={**base, "description": "游戏偏好与设备", "confirmed": False}
        ).status_code
        == 409
    )
    updated = client.put(
        "/api/topics", json={**base, "description": "游戏偏好与进度", "confirmed": True}
    )
    assert updated.status_code == 200
    assert (updated.json()["topic"], updated.json()["title"], updated.json()["description"]) == (
        "games",
        "游戏",
        "游戏偏好与进度",
    )
    moved_entry = client.put(
        f"/api/memories/{second.id}",
        json={
            "text": second.text,
            "topic": "games",
            "expected_revision": second.revision,
            "confirmed": True,
        },
    )
    assert moved_entry.status_code == 200 and moved_entry.json()["topic"] == "games"

    extra = backend._service.note("偶尔玩独立游戏", topic="general/indie")
    merge_body = {"source": "general/indie", "target": "games"}
    assert (
        client.post("/api/topics/merge", json={**merge_body, "confirmed": False}).status_code == 409
    )
    merged = client.post("/api/topics/merge", json={**merge_body, "confirmed": True})
    assert merged.status_code == 200 and merged.json() == {**merge_body, "moved": 1}
    assert {e.id for e in backend._service.topic_entries("games")} == {
        first.id,
        second.id,
        extra.id,
    }


def test_llm_usage_api_ranges_and_validation(client, backend):
    from datetime import datetime

    from syvrio.backend.infra.persistence.llm_usage import record_llm_usage

    today = datetime.now().date().isoformat()
    other_day_same_month = f"{today[:7]}-{'02' if today.endswith('-01') else '01'}"
    prev_month_day = "2020-01-15"

    record_llm_usage(
        backend._service.paths,
        provider="openai",
        model="gpt-4o",
        source="chat",
        prompt_tokens=100,
        completion_tokens=20,
        day=today,
    )
    record_llm_usage(
        backend._service.paths,
        provider="openai",
        model="gpt-4o-mini",
        source="title",
        prompt_tokens=30,
        completion_tokens=10,
        day=other_day_same_month,
    )
    record_llm_usage(
        backend._service.paths,
        provider="deepseek",
        model="deepseek-chat",
        source="dream",
        prompt_tokens=200,
        completion_tokens=50,
        day=prev_month_day,
    )

    resp_today = client.get("/api/usage/llm", params={"range": "today"})
    assert resp_today.status_code == 200
    assert resp_today.json()["range"] == "today"
    assert resp_today.json()["total"]["total_tokens"] == 120
    assert resp_today.json()["total"]["requests"] == 1

    resp_month = client.get("/api/usage/llm", params={"range": "month"})
    assert resp_month.status_code == 200
    assert resp_month.json()["range"] == "month"
    assert resp_month.json()["total"]["total_tokens"] == 160
    assert resp_month.json()["total"]["requests"] == 2

    resp_all = client.get("/api/usage/llm", params={"range": "all"})
    assert resp_all.status_code == 200
    assert resp_all.json()["range"] == "all"
    assert resp_all.json()["total"]["total_tokens"] == 410
    assert resp_all.json()["total"]["requests"] == 3
    assert [row["provider"] for row in resp_all.json()["by_provider"]] == ["deepseek", "openai"]

    resp_bad = client.get("/api/usage/llm", params={"range": "year"})
    assert resp_bad.status_code == 422


def test_export_session_and_documents_markdown(client, backend):
    from syvrio.backend.modules.memory import MemoryContext

    session = backend._sessions.create()
    backend._sessions.rename(session, "咖啡笔记")
    backend._sessions.append(session, user_msg("推荐一款手冲咖啡"))
    backend._sessions.append(
        session,
        {
            "type": "summary",
            "content": "讨论了浅烘手冲偏好。",
            "covered_records": 1,
            "distilled_ids": [],
        },
    )
    backend._sessions.append(
        session,
        {
            **assistant_msg("可以试试耶加雪菲水洗。"),
            "tool_calls": [{"id": "tc1", "name": "memory_recall", "arguments": {"q": "coffee"}}],
        },
    )
    backend._sessions.append(
        session,
        {
            "type": "tool",
            "id": "tool-1",
            "name": "memory_recall",
            "content": "search result with ```fence``` inside",
        },
    )
    backend._sessions.append(
        session,
        {
            "type": "turn_failed",
            "id": "failure-1",
            "message_id": "msg-failed",
            "content": "Upstream request timed out.",
        },
    )

    resp = client.get(f"/api/sessions/{session.id}/export.md")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/markdown")
    disposition = resp.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert "filename*=UTF-8''" in disposition
    assert resp.headers["cache-control"] == "no-store"
    assert "# 咖啡笔记" in resp.text
    assert "## Summary" in resp.text
    assert "推荐一款手冲咖啡" in resp.text
    assert "可以试试耶加雪菲水洗。" in resp.text
    assert "memory_recall" in resp.text
    assert '"arguments"' not in resp.text
    assert "<details>\n<summary>Tool result: memory_recall</summary>" in resp.text
    assert "````\nsearch result with ```fence``` inside\n````" in resp.text
    assert "</details>" in resp.text
    assert "### Turn Failed" in resp.text
    assert "Upstream request timed out." in resp.text

    missing = client.get("/api/sessions/s-20260101-000000-0000/export.md")
    assert missing.status_code == 404

    backend._service.memorize(
        MemoryDraft(
            topic="preferences",
            text="偏好浅烘咖啡",
            context=MemoryContext(event_time="2026-02-01", location="杭州"),
        )
    )
    backend._service.note("工作目录是个人区", topic="work")
    backend._service.profile.publish(
        "喜欢清淡风味。",
        {"generated_at": "2026-02-02T10:00:00Z", "fact_count": 2, "unique_count": 2},
    )

    all_doc = client.get("/api/documents/export.md", params={"scope": "all"})
    assert all_doc.status_code == 200
    assert all_doc.headers["content-type"].startswith("text/markdown")
    assert "filename*=UTF-8''" in all_doc.headers["content-disposition"]
    assert all_doc.headers["cache-control"] == "no-store"
    assert "## Profile" in all_doc.text and "喜欢清淡风味。" in all_doc.text
    assert "## Memories" in all_doc.text
    assert "偏好浅烘咖啡" in all_doc.text and "location: 杭州" in all_doc.text

    mem_doc = client.get("/api/documents/export.md", params={"scope": "memories"})
    assert mem_doc.status_code == 200
    assert "## Profile" not in mem_doc.text and "## Memories" in mem_doc.text

    prof_doc = client.get("/api/documents/export.md", params={"scope": "profile"})
    assert prof_doc.status_code == 200
    assert "# Syvrio Profile" in prof_doc.text and "## Memories" not in prof_doc.text

    topic_doc = client.get(
        "/api/documents/export.md", params={"scope": "memories", "topic": "preferences"}
    )
    assert topic_doc.status_code == 200
    assert "偏好浅烘咖啡" in topic_doc.text
    assert "工作目录是个人区" not in topic_doc.text

    bad_topic = client.get("/api/documents/export.md", params={"topic": "../bad"})
    assert bad_topic.status_code == 422


def test_chat_batch_merges_into_single_turn_when_idle_and_queues_when_busy(client, backend):
    seen_calls: list[list[str]] = []

    class RecordingGatedModel(GatedModel):
        def chat(self, messages, tools, on_delta=None, cancel=None, *, on_reasoning=None):
            seen_calls.append([str(m["content"]) for m in messages if m.get("role") == "user"])
            return super().chat(messages, tools, on_delta=on_delta, cancel=cancel)

    model = RecordingGatedModel()
    backend._runtime.model = model
    model.release.set()

    # 空闲态批量提交（例如带上前面失败的消息 + 新消息）：整批合入同一个 LLM 回合，不进队列。
    idle_resp = client.post(
        "/api/chat/batch",
        json={
            "session_id": None,
            "items": [
                {"message": "failed one", "submission_id": "1" * 32},
                {"message": "failed two", "submission_id": "2" * 32},
                {"message": "new message", "submission_id": "3" * 32},
            ],
        },
    )
    assert idle_resp.status_code == 202
    idle_payload = idle_resp.json()
    assert idle_payload["status"] == "started"
    sid = idle_payload["session_id"]
    assert sid
    assert idle_payload["active"]["submission_id"] == "1" * 32
    assert [m["submission_id"] for m in idle_payload["active"]["merged"]] == ["2" * 32, "3" * 32]
    assert client.get("/api/chat/queue").json()["waiting"] == []

    primary_turn = backend.scheduling.registry.get(idle_payload["active"]["turn_id"], sid)
    assert primary_turn.finished.wait(10)
    assert len(seen_calls) == 1
    assert [msg.splitlines()[-1] for msg in seen_calls[0][-3:]] == [
        "failed one",
        "failed two",
        "new message",
    ]
    assert backend._conversation.current.user_texts() == [
        "failed one",
        "failed two",
        "new message",
    ]

    # 幂等重放整批请求不会重复发送或新建回合。
    replay_resp = client.post(
        "/api/chat/batch",
        json={
            "session_id": None,
            "items": [
                {"message": "failed one", "submission_id": "1" * 32},
                {"message": "failed two", "submission_id": "2" * 32},
                {"message": "new message", "submission_id": "3" * 32},
            ],
        },
    )
    assert replay_resp.status_code == 202
    assert len(seen_calls) == 1

    # 忙碌态批量提交：整批按原顺序排入队列，并在当前回合结束后合并为一个回合发出。
    model.entered.clear()
    model.release.clear()
    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(collect, client, "running turn", sid)
        try:
            assert model.entered.wait(timeout=10)
            busy_resp = client.post(
                "/api/chat/batch",
                json={
                    "session_id": sid,
                    "items": [
                        {"message": "retry while busy", "submission_id": "4" * 32},
                        {"message": "follow up while busy", "submission_id": "5" * 32},
                    ],
                },
            )
            assert busy_resp.status_code == 202
            busy_payload = busy_resp.json()
            assert busy_payload["status"] == "queued"
            assert busy_payload["active"] is None
            assert [item["text"] for item in client.get("/api/chat/queue").json()["waiting"]] == [
                "retry while busy",
                "follow up while busy",
            ]
        finally:
            model.release.set()
        running.result(timeout=10)
        for receipt in busy_payload["receipts"]:
            assert backend.scheduling.registry.get(receipt["turn_id"], sid).finished.wait(10)

    assert len(seen_calls) == 3
    assert [msg.splitlines()[-1] for msg in seen_calls[2][-2:]] == [
        "retry while busy",
        "follow up while busy",
    ]
    assert client.get("/api/chat/queue").json()["waiting"] == []


def test_memory_write_history_backfills_previous_and_streams_content(client, backend):
    from syvrio.backend.modules.memory import MemoryCorrection

    store = backend._sessions
    service = backend._service

    # 1. 构造四类不含 previous 的旧历史工具记录：
    #    - 同会话原地修订（memory_versions 已清理草稿，靠更早的 memorize 工具记录找回）
    #    - 跨会话内容替换（靠 memories.supersedes 找回）
    #    - 跨会话仅改主题（靠 memory_versions 找回）
    #    - 状态演进 transition（靠 memories.supersedes 找回）与 deprecate（靠版本/兜底）
    origin = store.create()
    store.append(
        origin, {"type": "message", "role": "user", "id": "u-origin", "content": "记录饮食"}
    )
    old_cross = service.memorize(
        MemoryDraft(topic="food", text="早餐习惯喝牛奶" + "，平时不加糖" * 18),
        session_id=origin.id,
        message_id="u-origin",
    )
    old_topic = service.memorize(
        MemoryDraft(topic="notes", text="每周三晚上去游泳"),
        session_id=origin.id,
        message_id="u-origin",
    )
    old_trans = service.memorize(
        MemoryDraft(topic="work", text="在杭州做后端开发"),
        session_id=origin.id,
        message_id="u-origin",
    )

    session = store.create()
    store.append(
        session, {"type": "message", "role": "user", "id": "u-1", "content": "更新这些信息"}
    )
    same_mem = service.memorize(
        MemoryDraft(topic="food", text="午饭吃清汤面"),
        session_id=session.id,
        message_id="u-1",
    )
    same_after = service.correct(
        same_mem.id,
        MemoryCorrection(text="午饭吃清汤面配煎蛋"),
        session_scoped=True,
        session_id=session.id,
        message_id="u-1",
    )
    cross_after = service.correct(
        old_cross.id,
        MemoryCorrection(text="早餐改成喝黑咖啡" + "，偏爱深烘豆" * 18),
        session_scoped=True,
        session_id=session.id,
        message_id="u-1",
    )
    topic_after = service.correct(
        old_topic.id,
        MemoryCorrection(topic="habits"),
        session_scoped=True,
        session_id=session.id,
        message_id="u-1",
    )
    trans_after = service.transition(
        old_trans.id,
        MemoryDraft(topic="work", text="在上海做系统架构"),
        session_id=session.id,
        message_id="u-1",
    )
    dep_after = service.deprecate(
        topic_after.id,
        session_id=session.id,
        message_id="u-1",
    )

    # 故意按旧格式落盘（仅含 {"memory": ...}，不含 previous），验证读取历史时自动补齐且不截断。
    review_payload = json.dumps(
        {
            "status": "review_required",
            "related": [{"id": old_cross.id, "text": old_cross.text}] * 3,
        },
        ensure_ascii=False,
    )
    store.append(
        session,
        {
            "type": "assistant",
            "id": "a-hist",
            "content": "已全部更新。",
            "tool_calls": [
                {"id": "c0", "name": "memorize"},
                {"id": "c1", "name": "correct"},
                {"id": "c2", "name": "correct"},
                {"id": "c3", "name": "correct"},
                {"id": "c4", "name": "correct"},
                {"id": "c5", "name": "transition"},
                {"id": "c6", "name": "deprecate"},
            ],
        },
    )
    for call_id, name, payload in [
        (
            "c0",
            "memorize",
            json.dumps(
                {"memory": same_mem.as_recall().model_dump(exclude_none=True)}, ensure_ascii=False
            ),
        ),
        (
            "c1",
            "correct",
            json.dumps(
                {"memory": same_after.as_recall().model_dump(exclude_none=True)}, ensure_ascii=False
            ),
        ),
        ("c2", "correct", review_payload),
        (
            "c3",
            "correct",
            json.dumps(
                {"memory": cross_after.as_recall().model_dump(exclude_none=True)},
                ensure_ascii=False,
            ),
        ),
        (
            "c4",
            "correct",
            json.dumps(
                {"memory": topic_after.as_recall().model_dump(exclude_none=True)},
                ensure_ascii=False,
            ),
        ),
        (
            "c5",
            "transition",
            json.dumps(
                {"memory": trans_after.as_recall().model_dump(exclude_none=True)},
                ensure_ascii=False,
            ),
        ),
        (
            "c6",
            "deprecate",
            json.dumps(
                {"memory": dep_after.as_recall().model_dump(exclude_none=True)}, ensure_ascii=False
            ),
        ),
    ]:
        store.append(
            session,
            {
                "type": "tool",
                "id": f"t-{call_id}",
                "tool_call_id": call_id,
                "name": name,
                "ok": True,
                "content": payload,
            },
        )

    history = client.get(f"/api/sessions/{session.id}").json()
    tools_by_call = {
        item["tool_call_id"]: item for item in history["items"] if item["role"] == "tool"
    }

    # 同会话原地修订：从更早的 memorize 记录找回改前文本
    same_data = json.loads(tools_by_call["c1"]["content"])
    assert tools_by_call["c1"]["tool_content_truncated"] is False
    assert same_data["previous"]["text"] == "午饭吃清汤面"
    assert same_data["memory"]["text"] == "午饭吃清汤面配煎蛋"

    # review_required 不视为直出提交，长度超 300 仍保持截断
    assert tools_by_call["c2"]["tool_content_truncated"] is True

    # 跨会话替换：即使超 300 字也不截断，且经 supersedes 还原出改前有效态文本
    cross_data = json.loads(tools_by_call["c3"]["content"])
    assert tools_by_call["c3"]["tool_content_truncated"] is False
    assert len(tools_by_call["c3"]["content"]) > 300
    assert cross_data["previous"]["text"].startswith("早餐习惯喝牛奶")
    assert cross_data["previous"]["status"] == "active"
    assert cross_data["memory"]["text"].startswith("早餐改成喝黑咖啡")

    # 跨会话仅改主题：经 memory_versions 还原改前主题
    topic_data = json.loads(tools_by_call["c4"]["content"])
    assert topic_data["previous"]["topic"] == old_topic.topic
    assert topic_data["memory"]["topic"] == topic_after.topic

    # transition：经 supersedes 还原演进前事实
    trans_data = json.loads(tools_by_call["c5"]["content"])
    assert trans_data["previous"]["text"] == "在杭州做后端开发"
    assert trans_data["memory"]["text"] == "在上海做系统架构"

    # deprecate：还原 active -> deprecated
    dep_data = json.loads(tools_by_call["c6"]["content"])
    assert dep_data["previous"]["status"] == "active"
    assert dep_data["memory"]["status"] == "deprecated"

    # 2. 验证实时流式 tool_end 同时携带人类可读 text 与结构化 content（含 previous）
    live_session = store.create()
    store.append(
        live_session, {"type": "message", "role": "user", "id": "u-live0", "content": "旧记录"}
    )
    live_mem = service.memorize(
        MemoryDraft(topic="drinks", text="喜欢喝绿茶"),
        session_id=live_session.id,
        message_id="u-live0",
    )
    assert client.post(f"/api/sessions/{live_session.id}/switch").status_code == 200
    backend._runtime.model = FakeModel(
        [
            AssistantTurn(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-live",
                        name="correct",
                        arguments={
                            "memory_id": live_mem.id,
                            "text": "喜欢喝岩茶",
                            "expected_revision": live_mem.revision,
                        },
                    )
                ],
            ),
            AssistantTurn(content="已记下改喝岩茶。"),
        ]
    )
    events = collect(client, "其实我改喝岩茶了", live_session.id)
    tool_end = next(
        event for event in events if event["type"] == "tool_end" and event.get("name") == "correct"
    )
    assert tool_end["ok"] is True
    assert tool_end["text"] == "correct"
    streamed = json.loads(tool_end["content"])
    assert streamed["previous"]["text"] == "喜欢喝绿茶"
    assert streamed["memory"]["text"] == "喜欢喝岩茶"


def test_session_memories_endpoint_aggregates_changes_and_pending(client, backend):
    from syvrio.backend.modules.memory import MemoryCorrection

    store = backend._sessions
    service = backend._service

    other = store.create()
    store.append(other, {"type": "message", "role": "user", "id": "u-o", "content": "历史会话"})
    old_replace = service.memorize(
        MemoryDraft(topic="food", text="早餐喝豆浆"),
        session_id=other.id,
        message_id="u-o",
    )
    old_topic = service.memorize(
        MemoryDraft(topic="notes", text="周末爬山"),
        session_id=other.id,
        message_id="u-o",
    )
    unrelated = service.memorize(
        MemoryDraft(topic="misc", text="无关会话记忆"),
        session_id=other.id,
        message_id="u-o",
    )
    service.create_pending(
        MemoryDraft(topic="misc", text="无关待审"),
        "其他会话的问题？",
        [],
        session_id=other.id,
        message_id="u-o",
    )

    session = store.create()
    store.append(session, {"type": "message", "role": "user", "id": "u-s", "content": "今天更新"})
    added = service.memorize(
        MemoryDraft(topic="drinks", text="下午喝乌龙茶"),
        session_id=session.id,
        message_id="u-s",
    )
    replaced = service.correct(
        old_replace.id,
        MemoryCorrection(text="早餐改成喝黑咖啡"),
        session_scoped=True,
        session_id=session.id,
        message_id="u-s",
    )
    moved_topic = service.correct(
        old_topic.id,
        MemoryCorrection(topic="habits"),
        session_scoped=True,
        session_id=session.id,
        message_id="u-s",
    )
    pending = service.create_pending(
        MemoryDraft(topic="work", text="下周去深圳出差"),
        "是否需要长期记录？",
        [],
        session_id=session.id,
        message_id="u-s",
    )

    # 非法 session_id 拦截
    assert client.get("/api/memories/session", params={"session_id": "bad id"}).status_code == 422

    resp = client.get(
        "/api/memories/session", params={"session_id": session.id, "include_topics": True}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["session_id"] == session.id
    assert data["total"] == 3
    assert [item["id"] for item in data["pending"]] == [pending.id]
    assert len(data["topics"]) >= 3

    # 仅改主题不产生记忆版本，也不作为会话记忆变更展示。
    assert service.store.find(moved_topic.id).topic == "general/habits"
    ids = [item["id"] for item in data["memories"]]
    assert ids == [replaced.id, added.id]
    assert moved_topic.id not in ids
    assert old_replace.id not in ids
    assert unrelated.id not in ids

    by_id = {item["id"]: item for item in data["memories"]}
    assert by_id[added.id]["change_kind"] == "added"
    assert by_id[replaced.id]["change_kind"] == "updated"
    assert by_id[replaced.id]["previous"]["text"] == "早餐喝豆浆"

    # 用户在面板里手动编辑本会话记忆后，仍保留在该会话面板并展示最新正文与改前快照
    edit_resp = client.put(
        f"/api/memories/{added.id}",
        json={"text": "下午喝炭焙乌龙茶", "expected_revision": added.revision, "confirmed": True},
    )
    assert edit_resp.status_code == 200
    after_edit = client.get("/api/memories/session", params={"session_id": session.id}).json()
    edited_item = next(item for item in after_edit["memories"] if item["id"] == added.id)
    assert edited_item["text"] == "下午喝炭焙乌龙茶"
    assert edited_item["previous"]["text"] == "下午喝乌龙茶"


def test_health_reports_backup_failure_state_and_error(client, backend):
    body = client.get("/api/health").json()
    assert body["backup_state"] == "idle" and body["backup_error"] == ""
    backend.backup.record_failure(
        RuntimeError("Synthetic backup failure at /home/user/vault/secret.db")
    )
    failed = client.get("/api/health").json()
    assert failed["backup_state"] == "failed"
    # health 只暴露脱敏固定文案：异常原文里的本机路径与凭据片段不得外泄。
    assert failed["backup_error"] == (
        "Backup failed unexpectedly. Check the backup folder and diagnostics, then retry."
    )
    assert "Synthetic backup failure" not in failed["backup_error"]
    assert "/home/user/vault" not in failed["backup_error"]


def test_session_listing_reports_has_more_and_trims_extra_row(service):
    service.initialize_files()
    channel = WebBackend(service=service)
    for index in range(3):
        session = channel._sessions.create()
        channel._sessions.append(session, user_msg(f"message {index}"))
    first = channel.list_sessions(limit=2)
    assert len(first.items) == 2 and first.has_more is True
    last = channel.list_sessions(limit=10)
    assert len(last.items) == 3 and last.has_more is False


@pytest.mark.parametrize(
    "origin",
    [
        "http://127.0.0.1:3000",
        "http://user:pass@127.0.0.1:8746",
        "ftp://127.0.0.1:8746",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:notaport",
        "null",
    ],
)
def test_cross_port_and_malformed_origin_are_rejected(client, origin):
    response = client.post("/api/sessions", headers={"Origin": origin})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "untrusted_origin"


def test_custom_domain_without_explicit_port_allows_same_origin(backend):
    probe = new_client(
        backend,
        base_url="https://demo.ngrok-free.dev",
        allowed_hosts=["demo.ngrok-free.dev"],
    )
    response = probe.post("/api/sessions", headers={"Origin": "https://demo.ngrok-free.dev"})
    assert response.status_code == 201


def test_wildcard_listen_host_is_not_trusted(backend):
    probe = TestClient(
        create_app(backend, autostart=False, host="0.0.0.0"),
        base_url="http://0.0.0.0:8746",
    )
    response = probe.get("/api/health", headers={"Host": "0.0.0.0:8746"})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "untrusted_host"


def test_chat_batch_rejects_non_json_content_type_and_oversized_body(client):
    payload = json.dumps({"items": [{"message": "hi", "submission_id": "a" * 32}]}).encode("utf-8")
    rejected = client.post(
        "/api/chat/batch",
        content=payload,
        headers={"content-type": "text/plain"},
    )
    assert rejected.status_code == 415
    oversized = client.post(
        "/api/chat/batch",
        content=b'{"session_id":null,"items":[{"message":"'
        + b"x" * (2 * 1024 * 1024)
        + b'","submission_id":"'
        + b"a" * 32
        + b'"}]}',
        headers={"content-type": "application/json"},
    )
    assert oversized.status_code == 413


def test_unexpected_attachment_parse_failure_cleans_incoming_staging(client, backend, monkeypatch):
    from syvrio.backend.infra.persistence.attachments import AttachmentBatch

    def explode(self, paths):
        raise RuntimeError("synthetic parse failure")

    monkeypatch.setattr(AttachmentBatch, "parse_documents", explode)
    with pytest.raises(RuntimeError):
        client.post(
            "/api/chat/attachments",
            data={"message": "hi"},
            files=[("files", ("notes.txt", b"synthetic"))],
        )
    incoming = backend._service.paths.attachments_dir / ".incoming"
    assert not incoming.exists() or not list(incoming.iterdir())


def test_chat_batch_unexpected_failure_cleans_all_staged_batches(client, backend, monkeypatch):
    from syvrio.backend.infra.persistence.attachments import AttachmentBatch

    calls = 0

    def explode(self, paths):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("synthetic parse failure")

    monkeypatch.setattr(AttachmentBatch, "parse_documents", explode)
    payload = {
        "items": [
            {"message": "one", "submission_id": "1" * 32, "file_count": 1},
            {"message": "two", "submission_id": "2" * 32, "file_count": 1},
        ]
    }
    with pytest.raises(RuntimeError):
        client.post(
            "/api/chat/batch",
            data={"payload": json.dumps(payload)},
            files=[
                ("files", ("one.txt", b"first document")),
                ("files", ("two.txt", b"second document")),
            ],
        )
    incoming = backend._service.paths.attachments_dir / ".incoming"
    assert not incoming.exists() or not list(incoming.iterdir())


def test_chat_with_files_bounds_multipart_file_count(client):
    from syvrio.backend.infra.persistence.attachment_policy import ATTACHMENT_POLICY

    files = [
        ("files", (f"f{index}.txt", b"x")) for index in range(ATTACHMENT_POLICY.max_files * 4 + 1)
    ]
    response = client.post(
        "/api/chat/attachments",
        data={"message": "hi"},
        files=files,
    )
    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "invalid_upload"
    assert body["message"] == "Invalid multipart upload."
