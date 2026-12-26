from __future__ import annotations

import json
from datetime import timedelta, timezone

import pytest

from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.modules.chat.service.tools import build_tools
from syvrio.backend.modules.sessions.repo.query import SessionQuery
from syvrio.backend.modules.sessions.repo.store import SessionStore

UTC_PLUS_8 = timezone(timedelta(hours=8))


def _seed_session(
    db,
    session_id: str,
    *,
    title: str,
    started_at: str,
    events: list[tuple[str, str, str, str, str]],
    archived: int = 0,
    last_message_at: str | None = None,
) -> None:
    """events: list of (kind, message_id, role, at, content)."""
    last_at = last_message_at or (events[-1][3] if events else started_at)
    db.execute(
        """INSERT INTO sessions(id, started_at, updated_at, last_message_at, archived, title, messages)
           VALUES(?, ?, ?, ?, ?, ?, ?)""",
        (session_id, started_at, last_at, last_at, archived, title, len(events)),
    )
    for kind, mid, role, at, content in events:
        db.execute(
            """INSERT INTO session_events(session_id, kind, active, message_id, role, at, content, reasoning)
               VALUES(?, ?, 1, ?, ?, ?, ?, ?)""",
            (
                session_id,
                kind,
                mid,
                role,
                at,
                content,
                json.dumps({"text": "hidden chain of thought"}),
            ),
        )


def test_list_sessions_filters_by_date_title_and_excludes_archived(service):
    query = SessionQuery(service.paths)
    with transaction(service.paths) as db:
        # 2026-12-20 10:00 +08:00 == 02:00Z
        _seed_session(
            db,
            "s-dec20",
            title="Rust 学习计划",
            started_at="2026-12-20T02:00:00+00:00",
            events=[("message", "m1", "user", "2026-12-20T02:00:00+00:00", "开始学 Rust")],
        )
        # 跨日会话：2026-12-24 启动，2026-12-26 仍有消息
        _seed_session(
            db,
            "s-span",
            title="周末旅行路线",
            started_at="2026-12-24T04:00:00+00:00",
            events=[
                ("message", "m2", "user", "2026-12-24T04:00:00+00:00", "计划去杭州"),
                ("assistant", "m3", "assistant", "2026-12-26T01:30:00+00:00", "已整理行程"),
            ],
        )
        # 已归档会话，必须被排除
        _seed_session(
            db,
            "s-archived",
            title="Rust 归档记录",
            started_at="2026-12-25T02:00:00+00:00",
            events=[("message", "m4", "user", "2026-12-25T02:00:00+00:00", "归档内容")],
            archived=1,
        )

    all_page = query.list_sessions(current_session_id="s-span", zone=UTC_PLUS_8)
    assert [item["session_id"] for item in all_page["sessions"]] == ["s-span", "s-dec20"]
    assert all_page["sessions"][0]["is_current"] is True
    assert all_page["sessions"][1]["is_current"] is False
    assert all_page["has_more"] is False

    # 按单日筛选：跨日会话在 12-26 仍有活动，应命中；12-20 不命中
    dec26 = query.list_sessions(start_date="2026-12-26", end_date="2026-12-26", zone=UTC_PLUS_8)
    assert [item["session_id"] for item in dec26["sessions"]] == ["s-span"]

    # 按标题关键词筛选（不区分大小写）
    by_title = query.list_sessions(query="rust", zone=UTC_PLUS_8)
    assert [item["session_id"] for item in by_title["sessions"]] == ["s-dec20"]

    # 分页
    first = query.list_sessions(limit=1, offset=0, zone=UTC_PLUS_8)
    assert [item["session_id"] for item in first["sessions"]] == ["s-span"]
    assert first["has_more"] is True
    assert first["next_offset"] == 1
    second = query.list_sessions(limit=1, offset=first["next_offset"], zone=UTC_PLUS_8)
    assert [item["session_id"] for item in second["sessions"]] == ["s-dec20"]
    assert second["has_more"] is False

    with pytest.raises(ValueError):
        query.list_sessions(start_date="2026-12-26", end_date="2026-12-20", zone=UTC_PLUS_8)
    with pytest.raises(ValueError):
        query.list_sessions(start_date="2026-02-30", zone=UTC_PLUS_8)


def test_search_chats_supports_date_range_and_single_session_scope(service):
    query = SessionQuery(service.paths)
    with transaction(service.paths) as db:
        _seed_session(
            db,
            "s-old",
            title="十一月笔记",
            started_at="2026-11-10T02:00:00+00:00",
            events=[
                ("message", "m-old", "user", "2026-11-10T02:00:00+00:00", "密码箱放在书房"),
            ],
        )
        _seed_session(
            db,
            "s-new",
            title="十二月杂谈",
            started_at="2026-12-25T02:00:00+00:00",
            events=[
                ("message", "m-new", "user", "2026-12-25T02:00:00+00:00", "密码箱改放到卧室"),
            ],
        )
        _seed_session(
            db,
            "s-arch",
            title="归档会话",
            started_at="2026-12-26T02:00:00+00:00",
            events=[
                ("message", "m-arch", "user", "2026-12-26T02:00:00+00:00", "密码箱归档"),
            ],
            archived=1,
        )

    # 日期范围精确过滤
    dec_hits = query.search_chats(
        "密码箱",
        start_date="2026-12-01",
        end_date="2026-12-31",
        include_meta=True,
        zone=UTC_PLUS_8,
    )["results"]
    assert [hit["session_id"] for hit in dec_hits] == ["s-new"]
    assert dec_hits[0]["message_id"] == "m-new"
    assert isinstance(dec_hits[0]["seq"], int)
    assert dec_hits[0]["at"].startswith("2026-12-25")

    # 限定单条会话（即使 exclude_session 传同一个 ID，显式指定 session_id 仍允许查询）
    scoped = query.search_chats(
        "密码箱",
        exclude_session="s-old",
        session_id="s-old",
        include_meta=True,
        zone=UTC_PLUS_8,
    )["results"]
    assert [hit["session_id"] for hit in scoped] == ["s-old"]

    # 指定已归档会话报错
    with pytest.raises(KeyError):
        query.search_chats("密码箱", session_id="s-arch")


def test_read_session_enforces_char_budget_pagination_and_anchor(service):
    query = SessionQuery(service.paths)
    with transaction(service.paths) as db:
        events = []
        for idx in range(1, 16):
            role = "user" if idx % 2 else "assistant"
            kind = "message" if role == "user" else "assistant"
            events.append(
                (
                    kind,
                    f"m{idx}",
                    role,
                    f"2026-12-26T01:{idx:02d}:00+00:00",
                    f"第 {idx} 条消息：" + ("甲" * 180),
                )
            )
        # 插入一条工具事件（不应返回给 read_session）和一条超长消息（应被截断）
        events.append(("tool", "t1", "tool", "2026-12-26T01:16:00+00:00", "raw tool output"))
        events.append(
            ("assistant", "m-huge", "assistant", "2026-12-26T01:17:00+00:00", "超" * 3500)
        )
        _seed_session(
            db,
            "s-long",
            title="长会话测试",
            started_at="2026-12-26T01:01:00+00:00",
            events=events,
        )
        _seed_session(
            db,
            "s-archived",
            title="已归档",
            started_at="2026-12-26T02:00:00+00:00",
            events=[("message", "ma", "user", "2026-12-26T02:00:00+00:00", "不可读")],
            archived=1,
        )

    # 1. 默认读取最新一段，严格遵守 max_chars，且超长单条会被截断，不泄露 tool 和 reasoning
    latest = query.read_session("s-long", max_messages=10, max_chars=2500, zone=UTC_PLUS_8)
    assert latest["total_messages"] == 16  # 15 条普通 + 1 条超长，不含 tool
    assert latest["returned_chars"] <= 2500
    assert latest["has_later"] is False
    assert latest["has_earlier"] is True
    assert all(m["role"] != "tool" for m in latest["messages"])
    assert "hidden chain of thought" not in json.dumps(latest, ensure_ascii=False)
    last_msg = latest["messages"][-1]
    assert last_msg["message_id"] == "m-huge"
    assert last_msg["truncated"] is True
    assert last_msg["total_chars"] == 3500

    # 2. 用 before_seq 向前翻页，无遗漏、严格按 seq 递增
    earlier = query.read_session(
        "s-long", before_seq=latest["first_seq"], max_messages=4, max_chars=6000, zone=UTC_PLUS_8
    )
    assert earlier["returned_messages"] == 4
    assert earlier["last_seq"] < latest["first_seq"]
    assert earlier["has_later"] is True
    seqs = [m["seq"] for m in earlier["messages"]]
    assert seqs == sorted(seqs)

    # 3. 用 after_seq 向后翻页
    oldest = query.read_session(
        "s-long", order="oldest", max_messages=3, max_chars=6000, zone=UTC_PLUS_8
    )
    assert [m["message_id"] for m in oldest["messages"]] == ["m1", "m2", "m3"]
    assert oldest["has_earlier"] is False
    assert oldest["has_later"] is True
    nxt = query.read_session(
        "s-long", after_seq=oldest["last_seq"], max_messages=3, max_chars=6000, zone=UTC_PLUS_8
    )
    assert [m["message_id"] for m in nxt["messages"]] == ["m4", "m5", "m6"]
    assert nxt["has_earlier"] is True

    # 4. 用 anchor_message_id 围绕命中消息展开，紧预算下仍保证锚点必返回
    anchored = query.read_session(
        "s-long", anchor_message_id="m8", max_messages=5, max_chars=700, zone=UTC_PLUS_8
    )
    ids = [m["message_id"] for m in anchored["messages"]]
    assert "m8" in ids
    assert anchored["returned_chars"] <= 700
    assert anchored["has_earlier"] is True
    assert anchored["has_later"] is True

    # 5. 非法组合与已归档拦截
    with pytest.raises(ValueError):
        query.read_session("s-long", before_seq=5, after_seq=1)
    with pytest.raises(ValueError):
        query.read_session("s-long", max_chars=9000)
    with pytest.raises(KeyError):
        query.read_session("s-archived")


def test_agent_tools_expose_list_search_and_bounded_read_session(service):
    store = SessionStore(service.paths)
    current = store.create()
    other = store.create()
    store.rename(other, "架构讨论")
    store.append(
        other, {"type": "message", "id": "u1", "role": "user", "content": "我们采用三层架构"}
    )
    store.append(
        other, {"type": "assistant", "id": "a1", "content": "好的，entries 只依赖 modules。"}
    )
    store.append(
        other, {"type": "message", "id": "u2", "role": "user", "content": "守卫测试必须钉死"}
    )

    registry = build_tools(service, current, config=service.config)
    names = {item["function"]["name"] for item in registry.schemas()}
    assert {"list_sessions", "search_chats", "read_session"} <= names

    listed = registry.execute("list_sessions", {"query": "架构"})
    assert listed.ok
    assert listed.data["sessions"][0]["session_id"] == other.id

    searched = registry.execute("search_chats", {"query": "三层架构", "session_id": other.id})
    assert searched.ok
    hit = searched.data["results"][0]
    assert hit["session_id"] == other.id
    assert hit["message_id"] == "u1"
    assert "seq" in hit

    page = registry.execute(
        "read_session",
        {"session_id": other.id, "anchor_message_id": hit["message_id"], "max_chars": 4000},
    )
    assert page.ok
    assert page.data["returned_messages"] == 3
    assert "entries 只依赖 modules" in json.dumps(page.data, ensure_ascii=False)

    # 超过硬上限 8000 字的参数应被 Pydantic 拒绝
    rejected = registry.execute("read_session", {"session_id": other.id, "max_chars": 20000})
    assert not rejected.ok
