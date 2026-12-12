"""v46：首次重置=开户初始化；trader_activity 双流水。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant import live_workbench as lw


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def test_reset_creates_account_when_missing(tmp_path):
    """首次点重置=开户（不再 404），本金按传入值，审计留痕。"""
    c = _conn(tmp_path)
    r = lw.reset_paper_account(c, "advisor_portfolio", "初始化", initial_cash="5000")
    assert r["archived_account"] is None and r["chains_closed"] == 0
    acc = c.execute("SELECT cash, initial_cash FROM paper_account WHERE"
                    " account_id='advisor_portfolio'").fetchone()
    assert acc["cash"] == acc["initial_cash"] == "5000"
    a = c.execute("SELECT COUNT(*) FROM audit_log WHERE"
                  " action='paper_account_created'").fetchone()[0]
    assert a == 1
    # 第二次=正常重置封存
    r2 = lw.reset_paper_account(c, "advisor_portfolio", "正式重置", initial_cash="8000")
    assert r2["archived_account"].startswith("archived:")
    assert c.execute("SELECT cash FROM paper_account WHERE"
                     " account_id='advisor_portfolio'").fetchone()[0] == "8000"


def test_trader_activity_streams(tmp_path):
    c = _conn(tmp_path)
    now = ma_db.utcnow()
    c.execute("INSERT INTO market_wake_event(wake_id, run_id, symbol, strategy_id,"
              " wake_reason, bar_ts, wake_key, created_at) VALUES"
              " ('w1','r','600176.SH','s','ENTRY_ZONE_TOUCHED','2026-12-07T10:00:00+08:00',"
              " 'k',?)", (now,))
    act = lw.trader_activity(c)
    assert act["wakes"][0]["wake_reason"] == "ENTRY_ZONE_TOUCHED"
    assert act["decisions"] == []
