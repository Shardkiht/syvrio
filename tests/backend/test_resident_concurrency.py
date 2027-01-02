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


def test_multichannel_queue_persists_per_session_restores_lazily_and_survives_shutdown(service):
    from syvrio.backend.infra.llm import GenerationCancelled
    from syvrio.backend.infra.llm.models import AssistantTurn
    from syvrio.backend.infra.persistence.settings import read_setting, write_setting
    from syvrio.backend.modules.chat.conversation import QUEUE_SETTING_KEY

    class _GatedModel:
        def __init__(self, reply: str, cancel_getter=None) -> None:
            self.reply = reply
            self.cancel_getter = cancel_getter
            self.entered = Event()
            self.release = Event()

        def chat(self, messages, tools, on_delta=None, cancel=None, *, on_reasoning=None):
            self.entered.set()
            while not self.release.wait(0.01):
                active_cancel = cancel or (self.cancel_getter() if self.cancel_getter else None)
                if active_cancel is not None and active_cancel.is_set():
                    raise GenerationCancelled("stopped")
            active_cancel = cancel or (self.cancel_getter() if self.cancel_getter else None)
            if active_cancel is not None and active_cancel.is_set():
                raise GenerationCancelled("stopped")
            return AssistantTurn(content=self.reply)

    service.initialize_files()
    owner = APIChannel(service=service)
    owner.startup()
    sid_a = owner._sessions.create().id
    sid_b = owner._sessions.create().id

    chan_a = owner.directory.select("view-a", sid_a)
    chan_b = owner.directory.select("view-b", sid_b)
    model_a = _GatedModel("reply A", lambda: chan_a.conversation.cancel_event)
    model_b = _GatedModel("reply B", lambda: chan_b.conversation.cancel_event)
    chan_a.conversation.runtime.model = model_a
    chan_b.conversation.runtime.model = model_b

    _, turn_a = owner.directory.submit("view-a", "active A", sid_a)
    assert model_a.entered.wait(5)
    _, turn_b = owner.directory.submit("view-b", "active B", sid_b)
    assert model_b.entered.wait(5)
    owner.directory.submit("view-a", "queued A1", sid_a)
    owner.directory.submit("view-b", "queued B1", sid_b)

    # 两通道同时排队互不覆盖，按 session_id 分组落盘。
    persisted = read_setting(service.paths, QUEUE_SETTING_KEY)
    assert persisted == {sid_a: ["queued A1"], sid_b: ["queued B1"]}

    # 活动回合带未注入直接插话时触发停机：空 owner 不得抹掉子通道队列，直接插话也须保留。
    direct_req = chan_a.conversation.insert_message(turn_a.turn_id, "direct A0")
    assert direct_req is not None
    owner.shutdown()

    after_shutdown = read_setting(service.paths, QUEUE_SETTING_KEY)
    assert after_shutdown == {sid_a: ["direct A0", "queued A1"], sid_b: ["queued B1"]}

    # 重启后由 directory 托管，不孤立挂在 current_id=None 的 owner 上，且不阻塞更新。
    restarted = APIChannel(service=service)
    restarted.startup()
    try:
        assert restarted.conversation.current_id is None
        assert restarted.conversation.has_queued is False
        assert restarted.directory.busy is False

        # 空白页发新消息绝不会跨会话抢跑恢复队列。
        restarted.conversation.runtime.model = _GatedModel("blank ok")
        restarted.conversation.runtime.model.release.set()
        _, blank_turn = restarted.directory.submit("blank-view", "hello new", None)
        assert blank_turn.finished.wait(5)
        assert blank_turn.session_id not in {sid_a, sid_b}

        # 打开会话 A 才惰性加载其暂停队列，并登记到 registry 使 SSE 回放不 404。
        loaded_a = restarted.directory.select("view-a2", sid_a)
        state_a = restarted.directory.queue_state("view-a2")
        assert state_a["paused"] is True
        assert [row["text"] for row in state_a["waiting"]] == ["direct A0", "queued A1"]
        first_id = state_a["waiting"][0]["turn_id"]
        assert loaded_a.scheduling.registry.get(first_id, sid_a) is not None

        # 清空会话 A 后仅删除 A 的持久化键，尚未打开的会话 B 队列必须保留。
        for row in state_a["waiting"]:
            loaded_a.scheduling.remove_queued(row["turn_id"])
        assert read_setting(service.paths, QUEUE_SETTING_KEY) == {sid_b: ["queued B1"]}
    finally:
        restarted.shutdown()

    # 停机后再重启，未打开的会话 B 队列依然保留；且向后兼容旧版扁平列表格式。
    assert read_setting(service.paths, QUEUE_SETTING_KEY) == {sid_b: ["queued B1"]}
    write_setting(service.paths, QUEUE_SETTING_KEY, [{"session_id": sid_b, "line": "legacy B"}])
    legacy = APIChannel(service=service)
    legacy.startup()
    try:
        assert legacy.directory.busy is False
        legacy.directory.select("view-b2", sid_b)
        state_b = legacy.directory.queue_state("view-b2")
        assert state_b["paused"] is True
        assert [row["text"] for row in state_b["waiting"]] == ["legacy B"]
    finally:
        legacy.shutdown()


def test_select_turn_attempt_locks_target_session_and_reports_queue_revision(service):
    service.initialize_files()
    owner = APIChannel(service=service)
    store = owner._sessions
    target_session = store.create()
    target = target_session.id
    other = store.create().id
    store.append(target_session, {"type": "message", "id": "u1", "role": "user", "content": "q"})
    store.append(
        target_session,
        {
            "type": "assistant",
            "id": "a1",
            "turn_root": "u1",
            "attempt_id": "v1",
            "content": "one",
        },
    )
    store.append(
        target_session,
        {
            "type": "assistant",
            "id": "a2",
            "turn_root": "u1",
            "attempt_id": "v2",
            "content": "two",
        },
    )
    store.select_attempt(target_session, "u1", "v2")

    directory = owner.directory
    directory.select("busy-view", other)
    busy = directory.channel("busy-view")
    entered, release = Event(), Event()

    def hold():
        with busy.scheduling.operation("busy-check", require_idle=False):
            entered.set()
            assert release.wait(5)

    with ThreadPoolExecutor() as pool:
        holder = pool.submit(hold)
        try:
            assert entered.wait(5)
            # 目标会话未打开时不得回退锁调用者通道而误报 BUSY。
            unbound = busy.select_turn_attempt(target, "u1", "v1")
            assert unbound.attempt_id == "v1"
            assert unbound.attempt_active_index == 1
            assert unbound.items[0].content == "one"
            assert unbound.queue_revision is None

            target_channel = directory.select("target-view", target)
            before = target_channel.scheduling.queue_state()["revision"]
            switched = busy.select_turn_attempt(target, "u1", "v2")
            assert switched.attempt_id == "v2"
            assert switched.attempt_active_index == 2
            assert switched.items[0].content == "two"
            assert switched.queue_revision == before + 1
            assert switched.queue_revision == target_channel.scheduling.queue_state()["revision"]
        finally:
            release.set()
        holder.result(5)
