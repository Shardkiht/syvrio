"""保存证据的已提交版本；后台任务只持有逻辑提交号，不占用跨批次的读事务。"""

from __future__ import annotations

import sqlite3

from ....infra.jobs import active_evidence_commits
from ....infra.persistence.database import before_commit, encode


def group_changes(db: sqlite3.Connection) -> None:
    """同一业务事务的记忆、主题和推断共用一次提交号。外层提交时清除预留。"""
    if db.execute(
        "UPDATE revisions SET reserved=version+1 WHERE domain='evidence' AND reserved IS NULL"
    ).rowcount:
        before_commit(_finish_changes)


def _finish_changes(db: sqlite3.Connection) -> None:
    db.execute("UPDATE revisions SET reserved=NULL WHERE domain='evidence'")


def record_memory_version(db: sqlite3.Connection, memory_id: str) -> None:
    """由记忆写入路径显式推进证据提交号并保存当前内容版本。"""
    db.execute("UPDATE revisions SET version=coalesce(reserved,version+1) WHERE domain='evidence'")
    db.execute(
        """INSERT INTO memory_versions(
               memory_id,commit_id,topic,text,status,recorded_at,context,supersedes,
               session_id,message_id,extensions,revision)
           SELECT m.id,r.version,m.topic,m.text,m.status,m.recorded_at,m.context,m.supersedes,
                  m.session_id,m.message_id,m.extensions,m.revision
           FROM memories m CROSS JOIN revisions r
           WHERE m.id=? AND r.domain='evidence'
           ON CONFLICT(memory_id,commit_id) DO UPDATE SET
               topic=excluded.topic,text=excluded.text,status=excluded.status,
               recorded_at=excluded.recorded_at,context=excluded.context,
               supersedes=excluded.supersedes,session_id=excluded.session_id,
               message_id=excluded.message_id,extensions=excluded.extensions,
               revision=excluded.revision""",
        (memory_id,),
    )


def forget_new_memory(db: sqlite3.Connection, memory_id: str) -> None:
    """无依赖的新事实被本回合撤回时，同时作废其版本并推进证据提交号。"""
    group_changes(db)
    db.execute("UPDATE revisions SET version=reserved WHERE domain='evidence'")
    db.execute("DELETE FROM memory_versions WHERE memory_id=?", (memory_id,))


def forget_new_inference(db: sqlite3.Connection, inference_id: str) -> None:
    """撤回本回合新建的推断时清理版本并推进证据提交号，避免历史快照复活。"""
    group_changes(db)
    db.execute("DELETE FROM inference_versions WHERE inference_id=?", (inference_id,))
    if db.execute("DELETE FROM inferences WHERE id=?", (inference_id,)).rowcount:
        db.execute("UPDATE revisions SET version=reserved WHERE domain='evidence'")


def prune_unreferenced_drafts(db: sqlite3.Connection, memory_id: str) -> None:
    """同会话原地修订后清理未被推断引用、也不属于未完成后台固定读视图的草稿快照。"""
    latest = db.execute(
        "SELECT max(commit_id) FROM memory_versions WHERE memory_id=?", (memory_id,)
    ).fetchone()[0]
    if latest is None:
        return
    pinned: set[int] = {
        row[0]
        for row in db.execute(
            "SELECT DISTINCT memory_version FROM inference_sources "
            "WHERE memory_id=? AND memory_version IS NOT NULL",
            (memory_id,),
        ).fetchall()
    }
    for cut in active_evidence_commits(db):
        hit = db.execute(
            "SELECT max(commit_id) FROM memory_versions WHERE memory_id=? AND commit_id<=?",
            (memory_id, cut),
        ).fetchone()[0]
        if hit is not None:
            pinned.add(hit)
    for (commit_id,) in db.execute(
        "SELECT commit_id FROM memory_versions WHERE memory_id=? AND commit_id<?",
        (memory_id, latest),
    ).fetchall():
        if commit_id not in pinned:
            db.execute(
                "DELETE FROM memory_versions WHERE memory_id=? AND commit_id=?",
                (memory_id, commit_id),
            )


def current(db: sqlite3.Connection) -> int:
    return db.execute("SELECT version FROM revisions WHERE domain='evidence'").fetchone()[0]


def bump_memory_revision(db: sqlite3.Connection) -> int:
    """由业务写入路径推进记忆域全局版本，替代数据库修订触发器。"""
    row = db.execute(
        "UPDATE revisions SET version=version+1 WHERE domain='memories' RETURNING version"
    ).fetchone()
    return row[0]


def bump_topic_revision(db: sqlite3.Connection) -> int:
    """主题归档或记忆归属发生变化时推进主题域版本，用于刷新检索快照。"""
    db.execute("INSERT OR IGNORE INTO revisions(domain,version) VALUES ('topics',0)")
    row = db.execute(
        "UPDATE revisions SET version=version+1 WHERE domain='topics' RETURNING version"
    ).fetchone()
    return row[0]


# 读取和保护读视图共用可见性规则。先按记忆 ID 查切点对应的版本，避免扫描全部历史。
_VISIBLE_FACTS = """
    FROM memories m CROSS JOIN cuts c
    CROSS JOIN memory_versions v ON v.memory_id=m.id AND v.commit_id=(
        SELECT max(h.commit_id) FROM memory_versions h
        WHERE h.memory_id=m.id AND h.commit_id<=c.commit_id)
    WHERE v.status='active' AND coalesce((SELECT t.archived FROM topic_versions t
        WHERE t.name=v.topic AND t.commit_id<=c.commit_id ORDER BY t.commit_id DESC LIMIT 1), 0)=0
"""


def visible_facts(db: sqlite3.Connection, commit: int) -> list[sqlite3.Row]:
    return db.execute(
        f"""WITH cuts(commit_id) AS (VALUES(?))
            SELECT v.memory_id AS id,v.topic,v.text,v.context,v.status
            {_VISIBLE_FACTS} ORDER BY m.id""",
        (commit,),
    ).fetchall()


def active_versions(db: sqlite3.Connection, commit: int) -> list[sqlite3.Row]:
    """与 Dream 使用同一可见性切点，读取配对审核需要的版本和来源。"""
    return db.execute(
        f"""WITH cuts(commit_id) AS (VALUES(?))
            SELECT v.*,v.memory_id AS id,'' AS title {_VISIBLE_FACTS} ORDER BY m.id""",
        (commit,),
    ).fetchall()


def is_fact_pinned(db: sqlite3.Connection, memory_id: str) -> bool:
    """未结束任务持有固定读视图；完成行仅保留出处，放弃任务时删除其检查点。"""
    return (
        db.execute(
            f"""WITH cuts(commit_id) AS (SELECT value FROM json_each(?))
            SELECT 1 {_VISIBLE_FACTS} AND m.id=? LIMIT 1""",
            (encode(active_evidence_commits(db)), memory_id),
        ).fetchone()
        is not None
    )
