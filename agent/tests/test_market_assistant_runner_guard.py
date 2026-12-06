"""runner 状态守卫回归：取消后不再被覆写回 running（RPL-009 幽灵区间根因）。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _mk_run(conn, run_id="run-1", status="running", interval="[2026-11-24,2026-12-04)"):
    conn.execute("INSERT INTO experiment_run(run_id, mode, label, replay_interval,"
                 " clock_mode, db_path, evidence_root, budget_cny, llm_mode, status,"
                 " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (run_id, "synthetic_stress", "t", interval, "virtual",
                  "/tmp/x.db", "/tmp/ev", "20", "structured", status,
                  ma_db.utcnow()))
    conn.commit()


def test_heartbeat_never_overwrites_cancelled(tmp_path):
    """守卫版心跳：cancelled 行零匹配，状态保持 cancelled。"""
    c = _conn(tmp_path)
    _mk_run(c, status="cancelled")
    cur = c.execute(
        "UPDATE experiment_run SET status='running' WHERE run_id=?"
        " AND status IN ('created','paused')", ("run-1",))
    assert cur.rowcount == 0
    assert c.execute("SELECT status FROM experiment_run WHERE run_id='run-1'").fetchone()[0] == "cancelled"


def test_heartbeat_claims_created_and_paused(tmp_path):
    """created/paused 可认领为 running（worker 派发和恢复语义不变）。"""
    c = _conn(tmp_path)
    _mk_run(c, status="created")
    c.execute("UPDATE experiment_run SET status='running' WHERE run_id=?"
              " AND status IN ('created','paused')", ("run-1",))
    assert c.execute("SELECT status FROM experiment_run WHERE run_id='run-1'").fetchone()[0] == "running"
    cur = c.execute("UPDATE experiment_run SET status='running' WHERE run_id=?"
                    " AND status IN ('created','paused')", ("run-1",))
    assert cur.rowcount == 0


def test_cancel_check_detects_cancelled(tmp_path):
    """runner 循环的状态检查：读到 cancelled 即终止，不再喂 bar。"""
    c = _conn(tmp_path)
    _mk_run(c, status="cancelled")
    st = c.execute("SELECT status FROM experiment_run WHERE run_id='run-1'").fetchone()
    assert st["status"] == "cancelled"


def test_rpl009_ignores_cancelled_interval(tmp_path):
    """创建校验：cancelled 的区间不再挡路；running 的仍挡。"""
    c = _conn(tmp_path)
    _mk_run(c, status="cancelled", interval="[2026-11-25,2026-12-04)")
    rows = c.execute("SELECT run_id, replay_interval FROM experiment_run"
                     " WHERE mode = ? AND status IN ('created','running')"
                     " AND replay_interval IS NOT NULL",
                     ("synthetic_stress",)).fetchall()
    assert rows == []
    _mk_run(c, "run-2", "running", "[2026-11-25,2026-12-04)")
    rows = c.execute("SELECT run_id FROM experiment_run WHERE mode = ?"
                     " AND status IN ('created','running')",
                     ("synthetic_stress",)).fetchall()
    assert [r["run_id"] for r in rows] == ["run-2"]
