"""跟踪推断来源变更，使依赖推断的读取按事务提交的版本刷新。"""

from __future__ import annotations

import sqlite3


def install(db: sqlite3.Connection) -> None:
    # 推断记录的正文和来源分别落表，独立改动来源同样会改变 Dream 使用的证据。
    for event in ("INSERT", "UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER rev_inference_sources_{event} AFTER {event} ON inference_sources
            BEGIN UPDATE revisions SET version=version+1 WHERE domain='inferences'; END""")
