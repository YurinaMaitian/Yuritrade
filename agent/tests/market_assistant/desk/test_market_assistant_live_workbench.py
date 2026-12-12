"""v38 实时工作台：用量统计 / 模拟盘总览 / 便利贴 / 级联重置。"""

from __future__ import annotations

from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant import live_workbench as lw


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _seed_paper(c):
    now = ma_db.utcnow()
    c.execute("INSERT INTO paper_account(account_id, label, initial_cash, cash,"
              " created_at) VALUES ('advisor_portfolio','advisor','100000',"
              " '95000', ?)", (now,))
    c.execute("INSERT INTO position_lot(lot_id, account_id, symbol, quantity,"
              " cost_price, acquired_date, source_order) VALUES"
              " ('l1','advisor_portfolio','600176.SH',1000,'25.0',"
              " '2026-12-01','f1')")
    c.execute("INSERT INTO paper_fill(fill_id, order_id, account_id, symbol,"
              " side, quantity, price, amount, fee, source_ts, created_at)"
              " VALUES ('f1','o1','advisor_portfolio','600176.SH','buy',"
              " 1000,'25.0','25000','5','2026-12-04T09:31:00+08:00', ?)",
              (now,))
    c.execute("INSERT INTO nav_snapshot(account_id, at, nav, cash,"
              " positions_value) VALUES ('advisor_portfolio',"
              " '2026-12-04','103000','95000','8000')")
    c.commit()


def _seed_thesis(c):
    from src.market_assistant.ex_ante import create_thesis, create_validity
    create_thesis(c, "dec-1", "600176.SH", "big_yang_hold_v1", "plan-1",
                  "2026-12-05T10:00:00+08:00", "论点", "why",
                  ["s1"], ["e1"], [{"type": "price", "below": "24"}],
                  "假设持有也接受", "rev-1")
    create_validity(c, "dec-1", "2026-12-05T10:00:00+08:00",
                    "2026-12-05T10:00:30+08:00", ["ev-1"], "rev-1",
                    "2099-01-01T00:00:00+08:00")


def test_usage_stats_counts(tmp_path):
    c = _conn(tmp_path)
    for i in range(3):
        c.execute("INSERT INTO llm_analysis_run(run_id, model_env, purpose,"
                  " input_hash, output_json, cost_cny, ok, tokens_in,"
                  " tokens_out, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (f"r{i}", "cheap", "analyze", "h", "{}", "0.1", 1,
                   100, 200, ma_db.utcnow()))
    c.execute("INSERT INTO market_wake_event(wake_id, run_id, symbol,"
              " strategy_id, wake_reason, bar_ts, wake_key, created_at)"
              " VALUES ('w1','r','600176.SH','s','PERIODIC_REVIEW',"
              " '2026-12-05T10:00:00+08:00','k',?)", (ma_db.utcnow(),))
    s = lw.usage_stats(c)
    assert s["total"]["calls"] == 3 and s["total"]["tokens_in"] == 300
    assert s["total"]["wakes"] == 1 and s["total"]["tokens_out"] == 600


def test_paper_overview(tmp_path):
    c = _conn(tmp_path)
    _seed_paper(c)
    o = lw.paper_overview(c)
    assert o["nav_curve"][0]["nav"] == "103000"
    assert o["positions"][0]["symbol"] == "600176.SH"
    assert o["recent_fills"][0]["side"] == "buy"
    assert o["cash"] == "95000"


def test_sticky_board_and_pin(tmp_path):
    c = _conn(tmp_path)
    _seed_thesis(c)
    nid = lw.add_note(c, "本周重点看算力链回调机会")
    b = lw.sticky_board(c)
    assert len(b["theses"]) == 1 and b["theses"][0]["symbol"] == "600176.SH"
    assert b["pinned_notes"][0]["content"].startswith("本周重点")
    lw.unpin_note(c, nid)
    b2 = lw.sticky_board(c)
    assert b2["pinned_notes"] == []


def test_reset_cascade(tmp_path):
    """重置：旧账户封存、ACTIVE 链收口、新账户重建、记忆/便签不动。"""
    c = _conn(tmp_path)
    _seed_paper(c)
    _seed_thesis(c)
    lw.add_note(c, "别动我")
    r = lw.reset_paper_account(c, "advisor_portfolio", "22日验证完成，信任重置")
    assert r["chains_closed"] == 1
    assert r["archived_account"].startswith("archived:")
    acc = c.execute("SELECT cash, initial_cash FROM paper_account WHERE"
                    " account_id='advisor_portfolio'").fetchone()
    assert acc["cash"] == acc["initial_cash"] == "100000"
    assert c.execute("SELECT account_id FROM paper_account WHERE account_id"
                     " LIKE 'archived:%'").fetchone() is not None
    assert c.execute("SELECT status FROM decision_validity").fetchone()[0] == "SUPERSEDED"
    assert c.execute("SELECT COUNT(*) FROM user_note").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM audit_log WHERE"
                     " action='paper_account_reset'").fetchone()[0] == 1
    # v46：账户不存在=自动开户（不再 KeyError）
    r3 = lw.reset_paper_account(c, "ghost", "开户")
    assert r3["archived_account"] is None
    assert c.execute("SELECT 1 FROM paper_account WHERE account_id='ghost'").fetchone()


def test_files_and_briefings(tmp_path):
    c = _conn(tmp_path)
    now = ma_db.utcnow()
    c.execute("INSERT INTO official_document(doc_id, source_id, source_url,"
              " sha256, path, content_type, published_at, title, fetched_at,"
              " dedup_key) VALUES ('d1','s1','http://x','h','','text/html',"
              " '2026-12-05T09:00:00+08:00','中标公告',?,'k1')", (now,))
    from src.market_assistant.notifications.outbox import enqueue
    enqueue(c, "qq", "复盘简报", "内容", "b1", "p1")
    assert lw.files_list(c)[0]["title"] == "中标公告"
    assert lw.briefings(c)[0]["title"] == "复盘简报"
