"""验证更新交接与跨会话发送时的并发边界。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient

from syvrio.backend.composition.entry import create_api_channel as APIChannel
from syvrio.backend.entries.http.routes import create_api
from syvrio.backend.infra.persistence.errors import ConversationError
from syvrio.backend.infra.persistence.locking import VaultLock
from syvrio.backend.modules.chat.turns import ConversationTurn, TurnRegistry
from syvrio.backend.modules.memory.background import titles as titles
from syvrio.backend.modules.memory.repo.jobs import job_key

pytestmark = pytest.mark.web


def test_manual_maintenance_wakes_resident_and_allows_writes_during_comparison(
    service, resident_backend, monkeypatch
):
    import time

    from typer.testing import CliRunner

    from syvrio.cli import commands as cli

    _, client = resident_backend
    service.note("The lab supplies station tea")
    service.note("Station tea supplied by the lab")
    entered, release = Event(), Event()

    def compare(config, prompt, payload, schema):
        entered.set()
        assert release.wait(5)
        return schema(
            suggestions=[
                dict(
                    candidate_id=payload["candidates"][0]["id"],
                    kind="duplicate",
                    reason="Same supplier and tea",
                )
            ]
        )

    monkeypatch.setattr("syvrio.backend.modules.memory.background.maintenance.model.ask", compare)
    monkeypatch.setattr(cli, "_service", lambda config: client)
    runner = CliRunner()
    try:
        started = runner.invoke(cli.app, ["maintenance", "run"])
        assert started.exit_code == 0 and "queued" in started.stdout
        assert entered.wait(5)
        service.note("Independent synthetic foreground write")
        status = runner.invoke(cli.app, ["maintenance", "status"])
        assert status.exit_code == 0 and "queued" in status.stdout
    finally:
        release.set()
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        page = client.request("GET", "/api/maintenance")
        if page["job"]["state"] == "completed":
            break
        time.sleep(0.05)
    assert page["job"]["state"] == "completed" and len(page["items"]) == 1


def test_update_waits_for_title_and_prevents_new_background_work(service, tmp_path, monkeypatch):
    service.initialize_files()
    owner = APIChannel(service=service)
    bg = owner._background
    monkeypatch.setattr(
        "syvrio.backend.infra.jobs.activity.update_root", lambda: tmp_path / "update"
    )
    entered, finish = Event(), Event()

    def generate(*args):
        entered.set()
        assert finish.wait(10)
        return "Saved title"

    monkeypatch.setattr(titles, "generate", generate)
    sid = bg.sessions.create()
    bg.sessions.append(sid, {"type": "message", "id": "m1", "role": "user", "content": "Question"})
    bg.sessions.append(sid, {"type": "assistant", "id": "a1", "content": "Answer"})
    bg.request_title(sid.id)
    key = job_key(service.paths, "title", sid.id)
    api = create_api(owner, resident_token="local")
    with TestClient(
        api, base_url="http://127.0.0.1", headers={"X-Syvrio-Token": "local"}
    ) as client:
        ticket = {"ticket": "af" * 16}
        with ThreadPoolExecutor() as pool:
            work = pool.submit(bg._step_job, "title", key, Event())
            try:
                assert entered.wait(5)
                assert client.get("/api/update/instance").json()["busy"]
                assert client.post("/api/resident/update_drain", json=ticket).status_code == 409
                assert (
                    client.post(
                        "/api/update", json={"version": "1.0.0", "confirmed": True}
                    ).status_code
                    == 409
                )
            finally:
                finish.set()
            assert work.result(5)
        assert bg.sessions.load(sid.id).saved_title() == "Saved title"
        queued = bg.sessions.create()
        bg.sessions.append(
            queued, {"type": "message", "id": "m2", "role": "user", "content": "Next"}
        )
        bg.sessions.append(queued, {"type": "assistant", "id": "a2", "content": "Reply"})
        bg.request_title(queued.id)
        key = job_key(service.paths, "title", queued.id)
        with VaultLock(tmp_path / "update" / "update.lock"):
            assert client.post("/api/resident/update_drain", json=ticket).status_code == 200
            assert not bg._step_job("title", key, Event())
        # 无需新的 HTTP 写请求，更新进程退出后后台通道也会恢复。
        assert bg._step_job("title", key, Event())
        assert bg.sessions.load(queued.id).saved_title() == "Saved title"


def test_delivery_wait_does_not_block_other_view_or_rebind_after_navigation(service, monkeypatch):
    service.initialize_files()
    owner = APIChannel(service=service)
    directory = owner.directory
    first, second = (owner._sessions.create().id for _ in range(2))
    directory.select("a", first)
    directory.select("b", second)
    a = directory.channel("a").scheduling
    b = directory.channel("b").scheduling
    entered, finish = Event(), Event()

    def paused(text, sid, files, *, submission_id):
        entered.set()
        assert finish.wait(10)
        return ConversationTurn(sid, text, submission_id=submission_id)

    monkeypatch.setattr(a, "submit", paused)
    monkeypatch.setattr(
        b, "submit", lambda text, sid, files, **kwargs: ConversationTurn(sid, text, **kwargs)
    )
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(directory.submit_once, "a", "ab" * 16, "first", first)
        try:
            assert entered.wait(5)
            assert pool.submit(directory.queue_state, "b").result(2)["session_id"] == second
            other = pool.submit(directory.submit_once, "b", "cd" * 16, "second", second)
            assert other.result(2)["session_id"] == second
            with pytest.raises(ConversationError, match="being submitted"):
                directory.set_archived(first, True)
            pool.submit(directory.select, "a", second).result(2)
        finally:
            finish.set()
        assert pending.result(5)["session_id"] == first
    assert directory.queue_state("a")["session_id"] == second


def test_polling_one_busy_channel_leaves_the_directory_available(service, monkeypatch):
    service.initialize_files()
    directory = APIChannel(service=service).directory
    a = directory.channel("a").scheduling
    b = directory.channel("b").scheduling
    entered, finish = Event(), Event()
    original = a.queue_state

    def paused():
        entered.set()
        assert finish.wait(10)
        return original()

    monkeypatch.setattr(a, "queue_state", paused)
    with ThreadPoolExecutor() as pool:
        first = pool.submit(directory.queue_state, "a")
        try:
            assert entered.wait(5)
            assert (
                pool.submit(directory.queue_state, "b").result(2)["revision"]
                == b.queue_state()["revision"]
            )
        finally:
            finish.set()
        assert first.result(5)["session_id"] is None


def test_sqlite_receipt_waiting_for_writer_does_not_block_unrelated_view(service, monkeypatch):
    service.initialize_files()
    owner = APIChannel(service=service)
    first, second = (owner._sessions.create().id for _ in range(2))
    directory = owner.directory
    directory.select("a", first)
    directory.select("b", second)
    key = "ac" * 16
    receipts = owner._sessions.receipts
    receipts.reserve(key, "different-request", "previous")
    entered = Event()
    reserve = receipts.reserve

    def observed(*args):
        entered.set()
        return reserve(*args)

    monkeypatch.setattr(receipts, "reserve", observed)
    with ThreadPoolExecutor() as pool:
        with service.work.write():
            waiting = pool.submit(directory.submit_once, "a", key, "message", first)
            assert entered.wait(5)
            assert pool.submit(directory.queue_state, "b").result(2)["session_id"] == second
            assert not waiting.done()
        with pytest.raises(ConversationError) as rejected:
            waiting.result(5)
        assert rejected.value.code == "submission_conflict"


def test_submit_once_releases_receipt_after_unexpected_error(service):
    service.initialize_files()
    APIChannel(service=service)

    class MemoryReceipts:
        def __init__(self):
            self.rows: dict[str, tuple[str, str]] = {}

        def reserve(self, key, digest, instance):
            existing = self.rows.get(key)
            if existing is not None:
                return existing
            self.rows[key] = (digest, instance)
            return None

        def release(self, key):
            self.rows.pop(key, None)

    receipts = MemoryReceipts()
    submission_id = "ab" * 16
    registry = TurnRegistry()

    def fail_submit():
        raise RuntimeError("disk glitch")

    with pytest.raises(RuntimeError, match="disk glitch"):
        registry.submit_once(receipts, submission_id, "hello", None, None, fail_submit)
    assert submission_id not in receipts.rows

    turn = ConversationTurn(None, "hello", submission_id=submission_id)
    receipt = registry.submit_once(receipts, submission_id, "hello", None, None, lambda: turn)
    assert receipt["turn_id"] == turn.turn_id


def test_resident_health_route_is_async(service):
    import inspect

    owner = APIChannel(service=service)
    api = create_api(owner, resident_token="local")
    route = next(item for item in api.routes if getattr(item, "path", "") == "/api/resident")
    assert inspect.iscoroutinefunction(route.endpoint)
