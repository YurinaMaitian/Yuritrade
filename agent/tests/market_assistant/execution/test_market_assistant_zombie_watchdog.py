"""假 running 看门狗：心跳过期 → failed + 审计；活动实验不误杀。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant.exp_worker import ExperimentWorker


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _mk(c, run_id, status="running", worker="worker-1"):
    c.execute("INSERT INTO experiment_run(run_id, mode, label, replay_interval,"
              " clock_mode, db_path, evidence_root, budget_cny, llm_mode, status,"
              " worker_id, run_params, created_at)"
              " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (run_id, "historical_pit", "t", "[2026-12-01,2026-12-05)",
               "virtual", "/tmp/a.db", "/tmp/e", "20", "structured", status,
               worker, "{}", ma_db.utcnow()))
    c.commit()


def test_stale_running_reaped(tmp_path):
    """心跳过期 5 分钟的 running 实验 → failed + 审计。"""
    c = _conn(tmp_path)
    _mk(c, "run-dead")
    old_beat = "2026-12-05T15:00:00+08:00"
    c.execute("INSERT INTO system_metric(name, at, value_json) VALUES"
              " ('runner_virtual_now', 'run-dead', ?)",
              ('{"virtual_now": "2026-12-01T10:00:00+08:00",'
              ' "wall_at": "2026-12-05T15:00:00+08:00"}',))
    c.commit()
    w = ExperimentWorker(c, max_parallel=2, db_path="/tmp/x.db")
    reaped = w.reap_zombies(stale_seconds=120, now="2026-12-05T23:00:00+08:00")
    assert reaped == ["run-dead"]
    assert c.execute("SELECT status FROM experiment_run WHERE run_id='run-dead'"
                     ).fetchone()[0] == "failed"
    n = c.execute("SELECT COUNT(*) FROM audit_log WHERE action='experiment_zombie_reaped'"
                  ).fetchone()[0]
    assert n == 1


def test_fresh_heartbeat_not_reaped(tmp_path):
    """活动实验（心跳新鲜）不被误杀。"""
    c = _conn(tmp_path)
    _mk(c, "run-alive")
    import json as _json
    c.execute("INSERT INTO system_metric(name, at, value_json) VALUES"
              " ('runner_virtual_now', 'run-alive', ?)",
              (_json.dumps({"virtual_now": "", "wall_at": ma_db.utcnow()}),))
    c.commit()
    w = ExperimentWorker(c, max_parallel=2, db_path="/tmp/x.db")
    reaped = w.reap_zombies(stale_seconds=120)
    assert reaped == []
    assert c.execute("SELECT status FROM experiment_run WHERE run_id='run-alive'"
                     ).fetchone()[0] == "running"


def test_no_heartbeat_grace_period(tmp_path):
    """尚无心跳的 running（可能刚启动）本轮不杀，给宽限。"""
    c = _conn(tmp_path)
    _mk(c, "run-new")
    w = ExperimentWorker(c, max_parallel=2, db_path="/tmp/x.db")
    assert w.reap_zombies(stale_seconds=120) == []
    assert c.execute("SELECT status FROM experiment_run WHERE run_id='run-new'"
                     ).fetchone()[0] == "running"


def test_non_running_untouched(tmp_path):
    """paused/created 不受看门狗管辖（v10 守卫的职责边界）。"""
    c = _conn(tmp_path)
    _mk(c, "run-paused", status="paused")
    w = ExperimentWorker(c, max_parallel=2, db_path="/tmp/x.db")
    assert w.reap_zombies(stale_seconds=1) == []
