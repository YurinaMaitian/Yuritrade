"""SIM-006 / 成绩单：五维独立、阻断不可抵消、前向 not_tested。"""
from decimal import Decimal
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.scorecard import (
    compute_scorecard, assert_gate, ScorecardError, DIMENSIONS,
)


@pytest.fixture
def conn(tmp_path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    yield c
    c.close()


def _mk_run(conn):
    conn.execute(
        "INSERT INTO experiment_run(run_id, mode, label, replay_interval, clock_mode,"
        " db_path, evidence_root, budget_cny, llm_mode, status, created_at)"
        " VALUES ('run-1','historical_replay','t','[2026-11-01,2026-12-01)','virtual',"
        " 'db','ev','20','structured_extraction_only','done','2026-12-04')")
    conn.commit()


def test_scorecard_five_dimensions_and_not_tested(conn):
    _mk_run(conn)
    sc = compute_scorecard(conn, "run-1")
    assert set(sc["dimensions"].keys()) == set(DIMENSIONS)
    # 无泄漏、无 LLM：时间/环境/Agent 过；稳健性与前向 not_tested
    assert sc["dimensions"]["time_integrity"]["status"] == "PASS"
    assert sc["dimensions"]["strategy_robustness"]["status"] == "not_tested"
    assert sc["dimensions"]["forward_consistency"]["status"] == "not_tested"  # SIM-006
    assert_gate(sc)   # 不抛错


def test_scorecard_blocks_on_leak(conn):
    _mk_run(conn)
    conn.execute("INSERT INTO replay_leak_audit(leak_id, run_id, canary_id, path,"
                 " action, detail, created_at) VALUES ('l1','run-1','canary','ds',"
                 " 'blocked','future','2026-12-04')")
    conn.commit()
    sc = compute_scorecard(conn, "run-1")
    assert sc["dimensions"]["time_integrity"]["status"] == "FAIL"
    with pytest.raises(ScorecardError):
        assert_gate(sc)   # 阻断维度失败，不得以收益抵消


def test_scorecard_blocks_on_eod(conn):
    _mk_run(conn)
    conn.execute("INSERT INTO audit_log(at, actor, action, detail_json)"
                 " VALUES ('2026-12-04','x','replay_eod_blocked','{}')")
    conn.commit()
    with pytest.raises(ScorecardError):
        assert_gate(compute_scorecard(conn, "run-1"))
