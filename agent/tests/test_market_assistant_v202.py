"""v202：持仓日研（8:30 槽 / flat-position 双视图 / POSITION_RISK 唤醒 / 幂等）。"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_assistant import db as madb
from market_assistant import position_review


DEFAULT = {
    "facts_delta": "无",
    "risk_state": "缩量整理",
    "still_holding_reason": "锚点未破",
    "counter_evidence": "量能萎缩",
    "exit_review": "跌破成本下浮10%复核",
    "flat_view": "空仓视角：不会按原逻辑追",
    "position_view": "持仓视角：继续持有观察",
    "watch_level": "ok",
}


class _R:
    ok = True
    model_env = "test"
    error = None

    def __init__(self, structured):
        self.structured = structured


class Az:
    def __init__(self, structured=None, fail=False):
        self._s = structured or dict(DEFAULT)
        self._fail = fail
        self.calls = 0
        self.last_prompt = None
        self.last_schema = None

    def analyze(self, purpose, prompt, schema=None):
        self.calls += 1
        self.last_prompt = prompt
        self.last_schema = schema
        if self._fail:
            raise RuntimeError("provider down")
        return _R(self._s)


@pytest.fixture()
def conn(tmp_path):
    c = madb.open_db(tmp_path / "assistant.db")
    c.row_factory = sqlite3.Row
    yield c
    c.close()


PAPER = [{"symbol": "600176.SH", "account_type": "paper",
          "quantity": 500, "cost": 12.5}]


def test_run_daily_persists_and_idempotent(conn, monkeypatch):
    monkeypatch.setattr(position_review, "positions", lambda c: list(PAPER))
    az = Az()
    r1 = position_review.run_daily(conn, az, "2026-12-11")
    assert r1["reviewed"] == 1 and r1["positions"] == 1 and r1["high"] == 0
    row = conn.execute("SELECT * FROM position_daily_review").fetchone()
    assert row["symbol"] == "600176.SH" and row["account_type"] == "paper"
    payload = json.loads(row["payload_json"])
    assert payload["flat_view"].strip() and payload["position_view"].strip()
    assert row["watch_level"] == "ok"
    assert az.calls == 1
    r2 = position_review.run_daily(conn, az, "2026-12-11")
    assert r2["skipped"] == 1 and r2["reviewed"] == 0
    assert az.calls == 1


def test_high_watch_emits_position_risk_wake(conn, monkeypatch):
    monkeypatch.setattr(position_review, "positions", lambda c: list(PAPER))
    s = dict(DEFAULT)
    s["watch_level"] = "high"
    s["facts_delta"] = "核心客户砍单"
    az = Az(structured=s)
    r = position_review.run_daily(conn, az, "2026-12-11")
    assert r["high"] == 1
    wakes = conn.execute(
        "SELECT * FROM market_wake_event WHERE wake_reason='POSITION_RISK'").fetchall()
    assert len(wakes) == 1
    assert wakes[0]["symbol"] == "600176.SH"
    assert wakes[0]["wake_key"] == "position_review:600176.SH:2026-12-11"
    position_review.run_daily(conn, az, "2026-12-11")
    n = conn.execute(
        "SELECT COUNT(*) n FROM market_wake_event"
        " WHERE wake_reason='POSITION_RISK'").fetchone()
    assert n["n"] == 1


def test_ok_watch_no_wake(conn, monkeypatch):
    monkeypatch.setattr(position_review, "positions", lambda c: list(PAPER))
    r = position_review.run_daily(conn, Az(), "2026-12-11")
    assert r["high"] == 0
    n = conn.execute("SELECT COUNT(*) n FROM market_wake_event").fetchone()
    assert n["n"] == 0


def test_prompt_contains_position_discipline_and_cost(conn, monkeypatch):
    monkeypatch.setattr(position_review, "positions", lambda c: list(PAPER))
    az = Az()
    position_review.run_daily(conn, az, "2026-12-11")
    p = az.last_prompt
    assert "600176.SH" in p and "500 股" in p and "成本 12.50" in p
    assert "不得因已持仓而提高事实评分" in p
    assert "flat_view" in p and "position_view" in p
    assert az.last_schema == position_review.SCHEMA


def test_empty_positions_quiet(conn, monkeypatch):
    monkeypatch.setattr(position_review, "positions", lambda c: [])
    az = Az()
    r = position_review.run_daily(conn, az, "2026-12-11")
    assert r == {"positions": 0, "reviewed": 0, "high": 0, "skipped": 0}
    assert az.calls == 0
    n = conn.execute("SELECT COUNT(*) n FROM position_daily_review").fetchone()
    assert n["n"] == 0


def test_llm_failure_audits_and_continues(conn, monkeypatch):
    monkeypatch.setattr(position_review, "positions", lambda c: list(PAPER))
    az = Az(fail=True)
    r = position_review.run_daily(conn, az, "2026-12-11")
    assert r["reviewed"] == 0
    rows = conn.execute(
        "SELECT * FROM audit_log WHERE action='position_review_failed'").fetchall()
    assert len(rows) == 1
    n = conn.execute("SELECT COUNT(*) n FROM position_daily_review").fetchone()
    assert n["n"] == 0
