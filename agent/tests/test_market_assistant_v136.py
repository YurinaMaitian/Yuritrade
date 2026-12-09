"""v136 回归：手动持仓护栏 + 对话确认成交 + 投顾人格。"""
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_fwd = types.ModuleType("market_assistant.forward")
_fwd._strategy_inputs = lambda conn, day, syms: ({}, {})
sys.modules.setdefault("market_assistant.forward", _fwd)

from market_assistant import db as madb, live_review, trader_ask


class _O:
    ok = True


class _Az:
    def analyze(self, purpose, prompt, schema=None):
        self.last_prompt = prompt
        o = _O()
        o.structured = {"answer": "x"}
        return o


def _guard_setup(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.execute("""CREATE TABLE IF NOT EXISTS real_position_lot(
        lot_id TEXT PRIMARY KEY, account_id TEXT, symbol TEXT, quantity INTEGER,
        available INTEGER, cost_price TEXT, acquired_at TEXT, revision INTEGER)""")
    c.execute("INSERT INTO real_position_lot(lot_id,account_id,symbol,quantity,"
              "available,cost_price,acquired_at,revision)"
              " VALUES('l1','me','600176.SH',100,100,'20.00','2026-12-09T09:30:00',1)")
    c.execute("INSERT INTO minute_bar(symbol,source,bar_end_ts,open,high,low,close,"
              "volume,is_final) VALUES('600176.SH','akshare_forward',"
              "'2026-12-09T10:00:00','18','18','18','18',1000,1)")
    c.commit()
    lr = live_review.LiveReview.__new__(live_review.LiveReview)
    lr.conn = c
    lr._cst = lambda iso: "2026-12-09T10:05"
    return c, lr


def test_position_guard_fire_and_dedup(tmp_path):
    c, lr = _guard_setup(tmp_path)
    out = lr.maybe_position_guard("2026-12-09T10:05:00")
    assert out and out["fired"] == 1
    ev = c.execute("SELECT wake_reason FROM market_wake_event WHERE symbol='600176.SH'").fetchone()
    assert ev["wake_reason"] == "POSITION_RISK"
    out2 = lr.maybe_position_guard("2026-12-09T10:06:00")
    assert out2["fired"] == 0


def test_confirm_fill_by_dialog(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.execute("""CREATE TABLE IF NOT EXISTS real_trade_report(
        real_trade_id TEXT PRIMARY KEY, client_report_id TEXT, account_id TEXT,
        symbol TEXT, side TEXT, quantity INTEGER, price TEXT, executed_at TEXT,
        fee TEXT, status TEXT, reported_at TEXT, confirmed_at TEXT)""")
    c.execute("INSERT INTO real_trade_report(real_trade_id,client_report_id,symbol,side,"
              "quantity,price,status) VALUES('t1','manual-001','600176.SH','buy',100,"
              "'18.45','pending_confirmation')")
    c.commit()
    r1 = trader_ask.ask(c, _Az(), "确认成交 manual-001")
    assert "已确认入账" in r1["answer"]
    assert c.execute("SELECT status FROM real_trade_report WHERE client_report_id='manual-001'"
                     ).fetchone()["status"] == "confirmed"
    r2 = trader_ask.ask(c, _Az(), "确认成交 manual-001")
    assert "不在待确认状态" in r2["answer"]


def test_persona_in_chat_prompt(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    az = _Az()
    trader_ask.ask(c, az, "今天大盘怎么样")
    assert "投顾助手" in az.last_prompt
