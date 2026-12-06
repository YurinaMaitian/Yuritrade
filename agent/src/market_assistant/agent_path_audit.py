"""ISO-005：agent_path_not_exercised 标记。

trader=true 但无任何 Trader 调用证据的历史 run（如 trader_fn 未接线时期），
不得用于评价 Trader 提示词或 LLM 增量价值——批量打标 + 审计留痕。
调用证据 = llm_analysis_run 中 purpose 含 trader，或 audit_log 中
trader_* / trader_periodic_* 记录。
"""

from __future__ import annotations

import json
import sqlite3

from .db import utcnow


def mark_agent_path_not_exercised(conn: sqlite3.Connection) -> int:
    """扫描 experiment_run：trader 开启但零调用证据 → 标 agent_path_not_exercised。

    幂等：已标记的 run 跳过。返回新标记数。
    """
    rows = conn.execute(
        "SELECT run_id, run_params FROM experiment_run").fetchall()
    n = 0
    for r in rows:
        params = json.loads(r["run_params"] or "{}")
        if not params.get("trader"):
            continue
        rid = r["run_id"]
        already = conn.execute(
            "SELECT 1 FROM audit_log WHERE action = 'agent_path_not_exercised'"
            " AND detail_json LIKE ?", (f'%"run_id": "{rid}"%',)).fetchone()
        if already:
            continue
        ev1 = conn.execute(
            "SELECT 1 FROM llm_analysis_run WHERE run_id = ?"
            " AND purpose LIKE '%trader%'", (rid,)).fetchone()
        ev2 = conn.execute(
            "SELECT 1 FROM audit_log WHERE action LIKE 'trader%'"
            " AND detail_json LIKE ?", (f'%{rid}%',)).fetchone()
        if ev1 is None and ev2 is None:
            conn.execute(
                "INSERT INTO audit_log(at, actor, action, detail_json)"
                " VALUES (?,?,?,?)",
                (utcnow(), "agent_path_audit", "agent_path_not_exercised",
                 json.dumps({"run_id": rid,
                             "reason": "trader=true 但无 Trader 调用证据"
                                       "（trader_fn 未接线时期），不得用于"
                                       "评价 LLM 增量价值"}, ensure_ascii=False)))
            n += 1
    conn.commit()
    return n
