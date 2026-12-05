"""实验 Worker：队列领取、并行度、收割、合成事件透传。"""
import json
import os
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.exp_worker import ExperimentWorker, build_runner_argv


class FakeProc:
    def __init__(self, argv, env=None, cwd=None):
        self.argv = argv
        self.env = env
        self.rc = None
        self.pid = 1234
    def poll(self):
        return self.rc
    def wait(self):
        self.rc = 0


@pytest.fixture
def conn(tmp_path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    yield c
    c.close()


def _mk(conn, run_id, interval="[2026-11-25,2026-12-04)", mode="historical_pit"):
    conn.execute(
        "INSERT INTO experiment_run(run_id, mode, label, replay_interval, clock_mode,"
        " db_path, evidence_root, budget_cny, llm_mode, status, created_at,"
        " simulation_mode) VALUES (?,?,?,?, 'virtual', 'db','ev','20',"
        " 'structured_extraction_only','created', ?, ?)",
        (run_id, "historical_replay", "t", interval, mode, mode))
    conn.commit()


def test_worker_claim_launch_harvest(conn, tmp_path):
    _mk(conn, "run-a")
    launched = []
    def fake_popen(argv, env=None, cwd=None):
        p = FakeProc(argv, env, cwd)
        launched.append(p)
        return p
    w = ExperimentWorker(conn, max_parallel=1, db_path=str(tmp_path/"assistant.db"),
                         popen=fake_popen)
    rid = w.claim_and_launch("w1")
    assert rid == "run-a"
    assert "MARKET_ASSISTANT_DB" in launched[0].env
    assert "--run-id" in launched[0].argv
    row = conn.execute("SELECT status, worker_id FROM experiment_run WHERE run_id='run-a'").fetchone()
    assert row["status"] == "running" and row["worker_id"] == "w1"
    # 并行度 1：第二个实验排队
    _mk(conn, "run-b")
    assert w.claim_and_launch("w1") is None
    # 收割
    launched[0].rc = 0
    w.poll_completed()
    row = conn.execute("SELECT status FROM experiment_run WHERE run_id='run-a'").fetchone()
    assert row["status"] == "done"
    # 空位释放后可领取
    assert w.claim_and_launch("w1") == "run-b"


def test_worker_nonzero_rc_marks_failed(conn, tmp_path):
    _mk(conn, "run-x")
    procs = []
    def fake_popen(argv, env=None, cwd=None):
        p = FakeProc(argv, env, cwd); p.rc = 1; procs.append(p); return p
    w = ExperimentWorker(conn, max_parallel=2, popen=fake_popen)
    w.claim_and_launch()
    w.poll_completed()
    row = conn.execute("SELECT status FROM experiment_run WHERE run_id='run-x'").fetchone()
    assert row["status"] == "failed"


def test_synthetic_events_exported(conn, tmp_path):
    """事件随 run_id 从库读取：runner 不再需要 --synthetic 文件。"""
    _mk(conn, "run-s", mode="synthetic_stress")
    conn.execute("INSERT INTO synthetic_event(run_id, kind, symbol, visible_at,"
                 " payload_json, released, created_at) VALUES ('run-s','rumor',"
                 " '600176.SH','2026-11-26T10:00:00+08:00','{}',0,'now')")
    conn.commit()
    captured = {}
    def fake_popen(argv, env=None, cwd=None):
        captured["argv"] = argv
        return FakeProc(argv, env, cwd)
    w = ExperimentWorker(conn, max_parallel=1, popen=fake_popen)
    w.claim_and_launch()
    assert captured["argv"][captured["argv"].index("--run-id") + 1] == "run-s"
    assert "--synthetic" not in captured["argv"]
    ev = conn.execute("SELECT kind FROM synthetic_event WHERE run_id='run-s'").fetchone()
    assert ev["kind"] == "rumor"


def test_argv_build_modes():
    argv = build_runner_argv({"replay_interval": "[2026-11-25,2026-12-04)",
                              "simulation_mode": "synthetic_stress",
                              "llm_mode": "structured_extraction_only",
                              "run_id": "r9"})
    assert "--mode" in argv and "synthetic_stress" in argv
    assert argv[argv.index("--run-id") + 1] == "r9"
    assert "--synthetic" not in argv
