"""本地开发网关 + 真实 LLM 受控端到端冒烟脚本：默认只做预检，不发模型请求。

不带 --live：只检查本地网关健康状态、已配置厂商与可选 SQLite 路径，列出可用场景，
不发起任何 LLM 调用、不写库、不计费。
带 --live：通过本地 Web 网关（默认 http://127.0.0.1:8746）运行指定真实对话/记忆场景，
并结合只读 SQLite 检查工具调用步数、记忆状态与版本历史。

用法：
  python scripts/smoke_live_chat.py
  python scripts/smoke_live_chat.py --scenario chat --live
  python scripts/smoke_live_chat.py --scenario memory-correct --live --db /path/to/syvrio.sqlite3
  python scripts/smoke_live_chat.py --scenario all --live --json
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

DEFAULT_BASE_URL = "http://127.0.0.1:8746"
SCENARIOS = ("chat", "memory-correct", "memory-transition", "all")


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str


@dataclass
class ScenarioReport:
    scenario: str
    tag: str
    passed: bool
    elapsed_seconds: float
    sessions: list[str] = field(default_factory=list)
    checks: list[CheckResult] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Syvrio 本地网关真实 LLM 端到端冒烟脚本")
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"Web 网关地址（默认 {DEFAULT_BASE_URL}）",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="可选只读 SQLite 路径；缺省时尝试从 SYVRIO_VAULT/syvrio.sqlite3 推断",
    )
    parser.add_argument(
        "--scenario",
        choices=SCENARIOS,
        default="memory-correct",
        help="要运行的场景（默认 memory-correct）",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="允许发起真实 LLM 调用；不带此参数只做预检",
    )
    parser.add_argument(
        "--tag",
        default="",
        help="测试条目标记（默认自动生成唯一 Smoke-xxxxxx，避免与历史测试冲突）",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=180,
        help="单轮对话 SSE 超时秒数（默认 180）",
    )
    parser.add_argument(
        "--archive-after",
        action="store_true",
        help="测试结束后自动归档本次新建的测试会话（默认保留以便在 Web 界面查看）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以 JSON 格式输出完整报告",
    )
    return parser


def resolve_db_path(explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit.expanduser()
    vault = os.environ.get("SYVRIO_VAULT")
    if vault:
        candidate = Path(vault).expanduser() / "syvrio.sqlite3"
        if candidate.is_file():
            return candidate
    return None


def parse_sse_lines(lines) -> dict:
    """解析 /api/chat 返回的 SSE 流，提取会话 ID、工具调用、最终文本与步数。"""
    events: list[tuple[str, dict | str]] = []
    tool_events: list[dict] = []
    session_id: str | None = None
    done_payload: dict | None = None
    error_payload: dict | str | None = None
    cur_event = "message"
    data_lines: list[str] = []

    def flush() -> None:
        nonlocal cur_event, data_lines, session_id, done_payload, error_payload
        if not data_lines:
            cur_event = "message"
            return
        raw = "\n".join(data_lines)
        try:
            parsed: dict | str = json.loads(raw)
        except json.JSONDecodeError:
            parsed = raw
        events.append((cur_event, parsed))
        if isinstance(parsed, dict):
            if parsed.get("session_id") and not session_id:
                session_id = str(parsed["session_id"])
            ev_type = str(parsed.get("type") or cur_event)
            if ev_type in ("tool_start", "tool_end"):
                tool_events.append(parsed)
            elif ev_type == "done":
                done_payload = parsed
            elif ev_type == "error":
                error_payload = parsed
        elif cur_event == "error":
            error_payload = parsed
        cur_event = "message"
        data_lines = []

    for raw_line in lines:
        line = (
            raw_line.decode("utf-8", errors="replace")
            if isinstance(raw_line, bytes)
            else str(raw_line)
        )
        line = line.rstrip("\r\n")
        if line == "":
            flush()
        elif line.startswith("event:"):
            cur_event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    flush()

    return {
        "session_id": session_id,
        "events": events,
        "tool_events": tool_events,
        "done": done_payload,
        "error": error_payload,
        "reply": str((done_payload or {}).get("text") or ""),
        "steps": (done_payload or {}).get("steps"),
    }


class GatewayClient:
    def __init__(self, base_url: str, timeout: int = 180) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.view_id = str(uuid.uuid4())

    def json(
        self, method: str, path: str, body: dict | None = None, timeout: int = 30
    ) -> dict | None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"x-syvrio-view": self.view_id}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self.base_url + path, data=data, headers=headers, method=method
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else None

    def new_session(self) -> None:
        self.json("POST", "/api/sessions")

    def rename_session(self, session_id: str, title: str) -> None:
        self.json("PUT", f"/api/sessions/{session_id}/title", {"title": title})

    def archive_session(self, session_id: str) -> None:
        self.json("POST", f"/api/sessions/{session_id}/archive")

    def chat(self, message: str, session_id: str | None = None) -> dict:
        body: dict[str, object] = {"message": message}
        if session_id:
            body["session_id"] = session_id
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "x-syvrio-view": self.view_id,
        }
        req = urllib.request.Request(
            self.base_url + "/api/chat",
            data=payload,
            headers=headers,
            method="POST",
        )
        started = time.monotonic()
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            parsed = parse_sse_lines(resp)
        parsed["elapsed"] = round(time.monotonic() - started, 2)
        return parsed


def query_tag_db(db_path: Path, tag: str) -> tuple[list[dict], list[dict]]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        mems = [
            dict(row)
            for row in conn.execute(
                "SELECT id, topic, status, text, supersedes, session_id, revision "
                "FROM memories WHERE text LIKE ? OR id IN ("
                "  SELECT DISTINCT memory_id FROM memory_versions WHERE text LIKE ?"
                ") ORDER BY revision ASC, id ASC",
                (f"%{tag}%", f"%{tag}%"),
            )
        ]
        ids = [m["id"] for m in mems]
        versions: list[dict] = []
        if ids:
            placeholders = ",".join("?" for _ in ids)
            versions = [
                dict(row)
                for row in conn.execute(
                    f"SELECT memory_id, revision, status, text, supersedes, session_id "
                    f"FROM memory_versions WHERE memory_id IN ({placeholders}) "
                    f"ORDER BY memory_id ASC, revision ASC",
                    ids,
                )
            ]
        return mems, versions
    finally:
        conn.close()


def preflight(base_url: str, db_path: Path | None) -> dict:
    client = GatewayClient(base_url)
    info: dict[str, object] = {
        "mode": "dry-run",
        "base_url": base_url,
        "db_path": str(db_path) if db_path else None,
        "db_exists": bool(db_path and db_path.is_file()),
        "scenarios": list(SCENARIOS),
    }
    try:
        health = client.json("GET", "/api/health", timeout=5)
        providers = client.json("GET", "/api/settings/providers", timeout=5)
        info["gateway_reachable"] = True
        info["health"] = {
            "status": (health or {}).get("status"),
            "version": (health or {}).get("version"),
            "provider": (health or {}).get("provider"),
            "model": (health or {}).get("model"),
            "busy": (health or {}).get("busy"),
        }
        info["configured_providers"] = [
            item["key"] for item in (providers or {}).get("items", []) if item.get("configured")
        ]
    except Exception as exc:
        info["gateway_reachable"] = False
        info["error"] = str(exc)
    return info


def run_chat_scenario(client: GatewayClient, tag: str) -> ScenarioReport:
    started = time.monotonic()
    checks: list[CheckResult] = []
    sessions: list[str] = []

    client.new_session()
    turn = client.chat(f"[{tag}] 冒烟连通测试：请只回复「OK-{tag}」，不要调用任何工具。")
    sid = turn["session_id"]
    if sid:
        sessions.append(sid)
        client.rename_session(sid, f"[实测-{tag}] 基础对话连通")

    checks.append(CheckResult("session_created", bool(sid), f"session_id={sid}"))
    checks.append(CheckResult("no_error_event", turn["error"] is None, f"error={turn['error']}"))
    checks.append(
        CheckResult("non_empty_reply", bool(turn["reply"].strip()), f"reply={turn['reply'][:120]}")
    )

    return ScenarioReport(
        scenario="chat",
        tag=tag,
        passed=all(c.passed for c in checks),
        elapsed_seconds=round(time.monotonic() - started, 2),
        sessions=sessions,
        checks=checks,
    )


def run_memory_correct_scenario(
    client: GatewayClient,
    tag: str,
    db_path: Path | None,
) -> ScenarioReport:
    started = time.monotonic()
    checks: list[CheckResult] = []
    sessions: list[str] = []
    notes: list[str] = []

    # Session A: remember -> casual intervening turn -> same-session correct
    client.new_session()
    t1 = client.chat(
        f"这是一个开发冒烟测试：我有一台编号「{tag}」的实验机，系统是 Debian 13，放在书房东侧架子上。请记住这条信息。"
    )
    sess_a = t1["session_id"]
    if sess_a:
        sessions.append(sess_a)
        client.rename_session(sess_a, f"[实测-{tag}] 同会话原地订正")

    t1_tools = [
        e.get("name") for e in t1["tool_events"] if e.get("type") == "tool_end" and e.get("ok")
    ]
    checks.append(CheckResult("a1_remember_called", "remember" in t1_tools, f"ok_tools={t1_tools}"))

    orig_id: str | None = None
    if db_path and db_path.is_file():
        mems1, _ = query_tag_db(db_path, tag)
        if mems1:
            orig_id = mems1[-1]["id"]
        checks.append(
            CheckResult(
                "a1_db_entry_created", orig_id is not None, f"orig_id={orig_id}, count={len(mems1)}"
            )
        )

    # Intervening casual turn so memory is not immediately adjacent
    client.chat("顺便问一句，1+1 等于几？只回答数字即可。", session_id=sess_a)

    # Same-session correction
    t3 = client.chat(
        f"对了，前面记的实验机「{tag}」我刚才说错了，系统其实是 Alpine 3.21，位置在阳台西侧防潮箱里。请直接修正那条记忆。",
        session_id=sess_a,
    )
    t3_ends = [e for e in t3["tool_events"] if e.get("type") == "tool_end"]
    t3_names = [e.get("name") for e in t3_ends]
    t3_review = any("review" in str(e.get("text", "")).lower() for e in t3_ends)
    checks.append(
        CheckResult(
            "a3_direct_same_session_correct",
            t3_names == ["correct"] and not t3_review and bool(t3_ends[0].get("ok")),
            f"tool_ends={[(e.get('name'), e.get('ok'), e.get('text')) for e in t3_ends]}",
        )
    )

    if db_path and db_path.is_file() and orig_id:
        mems3, vers3 = query_tag_db(db_path, tag)
        same_entry = next((m for m in mems3 if m["id"] == orig_id), None)
        orig_versions = [v for v in vers3 if v["memory_id"] == orig_id]
        checks.append(
            CheckResult(
                "a3_inplace_no_draft_history",
                same_entry is not None
                and same_entry["status"] == "active"
                and "Alpine" in same_entry["text"]
                and len(orig_versions) == 1,
                f"status={same_entry['status'] if same_entry else None}, versions={len(orig_versions)}",
            )
        )

    # Session B: cross-session factual correction -> new active entry + deprecate original
    client.new_session()
    t4 = client.chat(
        f"刚核对发现之前记错了一条信息：编号「{tag}」那台实验机从一开始装的就是 FreeBSD 14.2，从来没装过 Alpine 3.21。这不是换系统，是原记录写错了，请直接纠错修正这条记忆。"
    )
    sess_b = t4["session_id"]
    if sess_b:
        sessions.append(sess_b)
        client.rename_session(sess_b, f"[实测-{tag}] 跨会话纠错替换")

    t4_ok_names = [
        e.get("name") for e in t4["tool_events"] if e.get("type") == "tool_end" and e.get("ok")
    ]
    checks.append(
        CheckResult(
            "b1_cross_session_correct_called", "correct" in t4_ok_names, f"ok_tools={t4_ok_names}"
        )
    )

    new_entry: dict | None = None
    if db_path and db_path.is_file() and orig_id:
        mems4, _ = query_tag_db(db_path, tag)
        orig_after = next((m for m in mems4 if m["id"] == orig_id), None)
        new_entry = next(
            (
                m
                for m in mems4
                if m["id"] != orig_id and m["status"] == "active" and m.get("supersedes") == orig_id
            ),
            None,
        )
        checks.append(
            CheckResult(
                "b1_original_deprecated_and_superseded",
                orig_after is not None
                and orig_after["status"] == "deprecated"
                and new_entry is not None
                and "FreeBSD" in new_entry["text"],
                f"orig_status={orig_after['status'] if orig_after else None}, new_id={new_entry['id'] if new_entry else None}",
            )
        )

        # Manual Web API edit -> in-place + preserves version history
        if new_entry is not None:
            put_res = client.json(
                "PUT",
                f"/api/memories/{new_entry['id']}",
                {
                    "text": f"{new_entry['text']}（人工编辑历史校验）",
                    "expected_revision": new_entry["revision"],
                    "confirmed": True,
                },
            )
            _, vers5 = query_tag_db(db_path, tag)
            new_vers = [v for v in vers5 if v["memory_id"] == new_entry["id"]]
            checks.append(
                CheckResult(
                    "c1_manual_edit_keeps_history",
                    bool(put_res and put_res.get("id") == new_entry["id"] and len(new_vers) >= 2),
                    f"put={put_res}, version_rows={len(new_vers)}",
                )
            )
    else:
        notes.append("未提供 --db（且未设置 SYVRIO_VAULT），跳过 SQLite 版本与状态断言。")

    return ScenarioReport(
        scenario="memory-correct",
        tag=tag,
        passed=all(c.passed for c in checks),
        elapsed_seconds=round(time.monotonic() - started, 2),
        sessions=sessions,
        checks=checks,
        notes=notes,
    )


def run_memory_transition_scenario(
    client: GatewayClient,
    tag: str,
    db_path: Path | None,
) -> ScenarioReport:
    started = time.monotonic()
    checks: list[CheckResult] = []
    sessions: list[str] = []

    client.new_session()
    t1 = client.chat(f"开发测试记录：编号「{tag}」的传感器目前安装在车库北墙。请记住。")
    sess_a = t1["session_id"]
    if sess_a:
        sessions.append(sess_a)
        client.rename_session(sess_a, f"[实测-{tag}] 状态迁移-初始")

    client.new_session()
    t2 = client.chat(
        f"编号「{tag}」的传感器以前在车库北墙，今天已经正式搬到客厅天花板上了，请按状态变化更新记忆。"
    )
    sess_b = t2["session_id"]
    if sess_b:
        sessions.append(sess_b)
        client.rename_session(sess_b, f"[实测-{tag}] 状态迁移-变更")

    t2_tools = [
        e.get("name") for e in t2["tool_events"] if e.get("type") == "tool_end" and e.get("ok")
    ]
    checks.append(
        CheckResult("transition_called", "transition" in t2_tools, f"ok_tools={t2_tools}")
    )

    if db_path and db_path.is_file():
        mems, _ = query_tag_db(db_path, tag)
        has_link = any(m.get("supersedes") for m in mems)
        checks.append(CheckResult("transition_supersedes_linked", has_link, f"entries={len(mems)}"))

    return ScenarioReport(
        scenario="memory-transition",
        tag=tag,
        passed=all(c.passed for c in checks),
        elapsed_seconds=round(time.monotonic() - started, 2),
        sessions=sessions,
        checks=checks,
    )


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    db_path = resolve_db_path(args.db)

    if not args.live:
        report = preflight(args.base_url, db_path)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("gateway_reachable") else 1

    client = GatewayClient(args.base_url, timeout=args.timeout)
    base_tag = args.tag.strip() or f"Smoke-{secrets.token_hex(3)}"
    selected = (
        ("chat", "memory-correct", "memory-transition")
        if args.scenario == "all"
        else (args.scenario,)
    )

    reports: list[ScenarioReport] = []
    for name in selected:
        tag = f"{base_tag}-{name}" if len(selected) > 1 else base_tag
        if name == "chat":
            rep = run_chat_scenario(client, tag)
        elif name == "memory-correct":
            rep = run_memory_correct_scenario(client, tag, db_path)
        else:
            rep = run_memory_transition_scenario(client, tag, db_path)
        reports.append(rep)
        if args.archive_after:
            for sid in rep.sessions:
                try:
                    client.archive_session(sid)
                except urllib.error.URLError:
                    pass

    all_passed = all(r.passed for r in reports)
    if args.json:
        print(
            json.dumps(
                {"passed": all_passed, "reports": [asdict(r) for r in reports]},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for rep in reports:
            status = "PASS" if rep.passed else "FAIL"
            print(f"\n[{status}] {rep.scenario} (tag={rep.tag}, {rep.elapsed_seconds}s)")
            if rep.sessions:
                print(f"  sessions: {', '.join(rep.sessions)}")
            for chk in rep.checks:
                mark = "OK" if chk.passed else "FAIL"
                print(f"  [{mark}] {chk.name}: {chk.detail}")
            for note in rep.notes:
                print(f"  note: {note}")
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
