"""v40：关注股 CRUD / 复盘包列表+导出 / 心里话 / 候选分档 / 重置自定义本金。"""

from __future__ import annotations

from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant import live_workbench as lw


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _seed(c):
    now = ma_db.utcnow()
    c.execute("INSERT INTO paper_account(account_id, label, initial_cash, cash,"
              " created_at) VALUES ('advisor_portfolio','a','100000','90000',?)",
              (now,))
    c.execute("INSERT INTO postmarket_review(review_id, plan_date,"
              " plan_vs_actual_json, fills_json, next_day_plan, created_at)"
              " VALUES ('r1','2026-12-04','[]','[]','次日计划X',?)", (now,))
    import json as _json
    _detail = _json.dumps({"symbol": "600176.SH", "reason": "量比不足"},
                          ensure_ascii=False)
    c.execute("INSERT INTO audit_log(at, actor, action, detail_json)"
              " VALUES (?, 'trader', 'trader_periodic_veto', ?)", (now, _detail))
    _cand = _json.dumps({"symbol": "600176.SH",
                         "struct_annotation": {"struct_grade": "A"}},
                        ensure_ascii=False)
    c.execute("INSERT INTO advisor_tiering(tiering_id, night_id, candidate_json,"
              " tier, reason, policy_action, shadow, created_at)"
              " VALUES ('t1','2026-12-05',?, '推荐','r','none',1,?)",
              (_cand, now))
    c.commit()


def test_watch_crud(tmp_path):
    c = _conn(tmp_path)
    # v207：显式建表再播种（open_db 迁移不含 instrument——v204/v206 同款教训）
    c.execute("CREATE TABLE IF NOT EXISTS instrument("
              " symbol TEXT PRIMARY KEY, code6 TEXT, name TEXT, exchange TEXT,"
              " is_etf INTEGER, is_st INTEGER, list_status TEXT)")
    # v206：add_watch 已接 v205 核验守卫——播种 instrument 后裸代码解析为规范代码
    now = ma_db.utcnow()
    for _sym, _code6, _name, _ex, _etf in (
            ("600176.SH", "600176", "中国巨石", "SH", 0),
            ("515880.SH", "515880", "通信ETF", "SH", 1)):
        c.execute("INSERT INTO instrument(symbol, code6, name, exchange, is_etf,"
                  " is_st, list_status) VALUES(?,?,?,?,?,0,'L')",
                  (_sym, _code6, _name, _ex, _etf))
    c.commit()
    lw.add_watch(c, "600176", "巨石")
    lw.add_watch(c, "515880")
    assert [w["symbol"] for w in lw.list_watch(c)] == ["600176.SH", "515880.SH"]
    lw.remove_watch(c, "600176.SH")
    assert [w["symbol"] for w in lw.list_watch(c)] == ["515880.SH"]
    with pytest.raises(ValueError):
        lw.add_watch(c, " ")
    # 守卫拒绝路径：库外代码拒收 + 审计
    with pytest.raises(ValueError):
        lw.add_watch(c, "999999")
    n = c.execute("SELECT COUNT(*) n FROM audit_log"
                  " WHERE action='watch_rejected'").fetchone()
    assert n["n"] == 1


def test_review_packages_and_thoughts_and_candidates(tmp_path):
    c = _conn(tmp_path)
    _seed(c)
    assert lw.review_packages(c)[0]["next_day_plan"] == "次日计划X"
    md = lw.export_review_markdown(c, "2026-12-04")
    assert "次日计划X" in md and "盘前计划与实际信号" in md
    th = lw.trader_thoughts(c)
    assert th[0]["symbol"] == "600176.SH" and "量比不足" in th[0]["reason"]
    cd = lw.advisor_candidates(c)
    assert cd[0]["tier"] == "推荐" and cd[0]["grade"] == "A"


def test_reset_with_custom_cash(tmp_path):
    c = _conn(tmp_path)
    _seed(c)
    lw.reset_paper_account(c, "advisor_portfolio", "贴近实盘", initial_cash="5000")
    acc = c.execute("SELECT cash, initial_cash FROM paper_account WHERE"
                    " account_id='advisor_portfolio'").fetchone()
    assert acc["cash"] == acc["initial_cash"] == "5000"
    # 不传本金则沿用旧值
    lw.reset_paper_account(c, "advisor_portfolio", "再来一轮")
    acc2 = c.execute("SELECT cash FROM paper_account WHERE"
                     " account_id='advisor_portfolio'").fetchone()
    assert acc2["cash"] == "5000"
