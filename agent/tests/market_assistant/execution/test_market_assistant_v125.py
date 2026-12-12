"""v125 回归：as-of 门控/批幂等/有效期与 TTL（000823 僵尸单事故根修）。"""
import re
import sys
import types
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

# stub 掉 forward 重依赖（本测试直喂 pb_daily/pb_agg）
_fwd = types.ModuleType("market_assistant.forward")
_fwd._strategy_inputs = lambda conn, day, syms: ({}, {})
sys.modules.setdefault("market_assistant.forward", _fwd)

from market_assistant import strategy_runner as R
from market_assistant.broker.engine import BrokerEngine, PaperAccount
from market_assistant.scripts.universe_seed import CREATE_INSTRUMENT

DAY = "2026-12-07"
NEXT = "2026-12-08"
SYM = "600176.SH"

FUNNEL_DDL = """CREATE TABLE strategy_funnel_daily(day TEXT, symbol TEXT,
 strategy_id TEXT, stage TEXT, reason TEXT, ref_id TEXT, count INTEGER,
 created_at TEXT, PRIMARY KEY(day, symbol, strategy_id, stage, reason, ref_id))"""
ENTRY_PLAN_DDL = """CREATE TABLE entry_plan (
 entry_plan_id TEXT PRIMARY KEY, signal_id TEXT NOT NULL, playbook_id TEXT NOT NULL,
 playbook_version TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
 zone_lower_raw TEXT NOT NULL, zone_upper_raw TEXT NOT NULL,
 trigger_definition TEXT NOT NULL DEFAULT '',
 reference_price_raw TEXT NOT NULL DEFAULT '',
 invalidation_price_raw TEXT, valid_from TEXT NOT NULL, valid_until TEXT NOT NULL,
 order_type TEXT NOT NULL DEFAULT 'limit', order_ttl_minutes INTEGER NOT NULL DEFAULT 15,
 max_chase_pct TEXT NOT NULL DEFAULT '0.002', price_caliber TEXT NOT NULL DEFAULT 'raw',
 feature_snapshot_hash TEXT NOT NULL DEFAULT '', config_hash TEXT NOT NULL DEFAULT '',
 used INTEGER NOT NULL DEFAULT 0, invalidation_basis TEXT DEFAULT '',
 created_at TEXT)"""
PARENT_DDL = """CREATE TABLE official_document(doc_id TEXT PRIMARY KEY, source_id TEXT,
 source_url TEXT, sha256 TEXT, path TEXT, content_type TEXT, published_at TEXT,
 title TEXT, fetched_at TEXT, dedup_key TEXT);
CREATE TABLE document_event(event_id TEXT PRIMARY KEY, doc_id TEXT, symbol TEXT,
 event_type TEXT, importance TEXT, half_life_minutes INTEGER, title TEXT,
 published_at TEXT, created_at TEXT);"""
PAPER_ORDER_DDL = """CREATE TABLE paper_order(
 order_id TEXT PRIMARY KEY, client_order_id TEXT, account_id TEXT,
 signal_id TEXT, decision_id TEXT, symbol TEXT, side TEXT, order_type TEXT,
 quantity INTEGER, limit_price TEXT, decision_ts TEXT, status TEXT,
 receive_seq INTEGER, created_at TEXT, updated_at TEXT, reject_reason TEXT)"""
SIGNAL_DDL = """CREATE TABLE signal(signal_id TEXT PRIMARY KEY, event_id TEXT,
 doc_id TEXT, run_id TEXT, symbol TEXT, direction INTEGER, confidence TEXT,
 reasoning TEXT, model_env TEXT, status TEXT, created_at TEXT)"""
BROKER_DDL_SRC = (Path(__file__).resolve().parents[3]   # v236.3：目录深度+2
                / "src" / "market_assistant" / "db.py").read_text()
BROKER_DDL = ";\n".join(
    re.search(r"CREATE TABLE IF NOT EXISTS " + t + r"\s*\([^;]*\)",
              BROKER_DDL_SRC, re.S).group(0)
    for t in ["paper_account", "position_lot", "paper_fill",
              "account_ledger", "nav_snapshot"]) + ";"


def _bars():
    rows = [(f"2026-11-{min(i+1,30):02d}", 10.0, 10.2, 9.8, 10.0, 1000)
            for i in range(24)]
    rows[20] = ("2026-11-21", 10.0, 11.6, 10.0, 11.5, 5000)   # 旧突破（as-of 应跳过）
    rows.append((DAY, 10.1, 12.6, 10.0, 12.5, 5000))          # 当日新突破（放行）
    return rows


def _conn(tmp_path):
    import sqlite3
    c = sqlite3.connect(tmp_path / "t.db")
    c.row_factory = sqlite3.Row
    c.execute(SIGNAL_DDL)
    c.execute(ENTRY_PLAN_DDL)
    c.execute(FUNNEL_DDL)
    c.executescript(PARENT_DDL)
    c.execute(PAPER_ORDER_DDL)
    c.executescript(CREATE_INSTRUMENT)
    c.executescript(BROKER_DDL)
    c.commit()
    return c


def _run(c):
    engines = {R.STRATEGY_BREAKOUT: BrokerEngine(
                   PaperAccount(R.STRATEGY_BREAKOUT, Decimal("100000")),
                   order_ttl_minutes=15),
               R.STRATEGY_PULLBACK: BrokerEngine(
                   PaperAccount(R.STRATEGY_PULLBACK, Decimal("100000")),
                   order_ttl_minutes=15)}
    return R.run_daily_strategies(
        c, engines, {SYM: _bars()}, {SYM: (DAY, 10.1, 12.6, 10.0, 12.5, 5000)},
        DAY, Decimal("19.5"), "live", next_day=NEXT)


class _FakeSig:
    def __init__(self, d):
        self.breakout_date = d
        self.feature_hash = "ab" * 16


def test_filter_asof_unit():
    fresh, nskip = R.filter_asof(
        [_FakeSig(DAY), _FakeSig("2026-09-08"), _FakeSig(DAY)], DAY)
    assert len(fresh) == 2 and nskip == 1


def test_asof_gate_validity_ttl(tmp_path):
    c = _conn(tmp_path)
    out = _run(c)
    assert out[R.STRATEGY_BREAKOUT]["signals"] == 1, out
    stored = c.execute("SELECT reasoning FROM signal").fetchone()["reasoning"]
    assert stored.startswith("[trend_breakout_v1]") and "#" in stored
    plan = c.execute("SELECT valid_until, order_ttl_minutes FROM entry_plan").fetchone()
    assert plan["valid_until"] == f"{NEXT}T23:59:59+08:00"
    assert plan["order_ttl_minutes"] == 1140


def test_batch_rerun_idempotent(tmp_path):
    c = _conn(tmp_path)
    _run(c)
    out2 = _run(c)
    assert out2[R.STRATEGY_BREAKOUT]["signals"] == 0
    assert c.execute("SELECT COUNT(*) FROM signal").fetchone()[0] == 1
    f = {r["stage"]: r["count"] for r in c.execute(
        "SELECT stage, SUM(count) count FROM strategy_funnel_daily GROUP BY stage")}
    assert f.get("duplicate_batch_run", 0) == 1
