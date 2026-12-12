"""§8.7 策略胶水层：日线策略批处理 / 独立账户 / 支撑退出监控。"""

from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant.strategy_runner import (
    STRATEGY_BREAKOUT, STRATEGY_PULLBACK,
    ensure_strategy_engines, run_daily_strategies)
from src.market_assistant.strategy_exit_monitor import (
    STRATEGY_EXIT, eod_close_break_check, intraday_break_check)
from src.market_assistant.broker.engine import PaperAccount, BrokerEngine


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _uptrend(n=30):
    return [(f"2026-11-{i+1:02d}", str(D("10")+D("0.1")*i-D("0.05")),
             str(D("10")+D("0.1")*i+D("0.1")), str(D("10")+D("0.1")*i-D("0.1")),
             str(D("10")+D("0.1")*i), 1000000) for i in range(n)]


def test_independent_accounts(tmp_path):
    """§8.4：每个策略独立 paper 账户，互不混账。"""
    c = _conn(tmp_path)
    engs = ensure_strategy_engines(c)
    assert set(engs) == {STRATEGY_BREAKOUT, STRATEGY_PULLBACK}
    assert engs[STRATEGY_BREAKOUT].account.account_id != engs[STRATEGY_PULLBACK].account.account_id
    n = c.execute("SELECT COUNT(*) FROM paper_account").fetchone()[0]
    assert n == 2
    engs2 = ensure_strategy_engines(c)     # 幂等：不重复建
    assert c.execute("SELECT COUNT(*) FROM paper_account").fetchone()[0] == 2


def test_breakout_full_pipeline(tmp_path):
    """放量突破 → signal → EntryPlan → 限价单落库（全链路）。"""
    c = _conn(tmp_path)
    engs = ensure_strategy_engines(c)
    rows = _uptrend()
    prev_high = max(D(r[2]) for r in rows)
    agg = ("2026-12-01", str(prev_high-D("1")), str(prev_high+D("2")),
           str(prev_high-D("1")), str(prev_high+D("1.5")), 9000000)
    res = run_daily_strategies(c, engs, {"600176.SH": rows},
                               {"600176.SH": agg}, "2026-12-01",
                               D(str(prev_high+D("1.2"))), "run-1")
    assert res[STRATEGY_BREAKOUT]["signals"] == 1
    assert res[STRATEGY_BREAKOUT]["orders"] == 1
    assert c.execute("SELECT COUNT(*) FROM paper_order").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM entry_plan").fetchone()[0] == 1
    # 独立账户：订单挂在突破账户下
    o = c.execute("SELECT account_id FROM paper_order").fetchone()
    assert o[0] == STRATEGY_BREAKOUT


def test_no_signal_no_order(tmp_path):
    """无突破日：零信号零订单（漏斗不空转）。"""
    c = _conn(tmp_path)
    engs = ensure_strategy_engines(c)
    rows = _uptrend()
    last = D(rows[-1][4])
    agg = ("2026-12-01", str(last-D("0.05")), str(last+D("0.1")),
           str(last-D("0.1")), str(last), 1000000)   # 平量不突破
    res = run_daily_strategies(c, engs, {"600176.SH": rows},
                               {"600176.SH": agg}, "2026-12-01",
                               last + D("0.1"), "run-1")
    assert res[STRATEGY_BREAKOUT]["signals"] == 0
    assert c.execute("SELECT COUNT(*) FROM paper_order").fetchone()[0] == 0




def _fill_buy(engs, sym, ts, px):
    """喂两根 bar：首根是订单第一次成交机会标记（bars_seen<2 跳过），
    第二根才真正撮合（TTL 语义，runner 同款）。"""
    from src.market_assistant.broker.engine import Bar
    h, m = int(ts[11:13]), int(ts[14:16])
    ts2 = f"{ts[:11]}{h:02d}:{m+1:02d}{ts[16:]}"
    for t in (ts, ts2):
        engs[STRATEGY_BREAKOUT].on_bar(
            Bar(symbol=sym, source_ts=t, open=px, high=px, low=px, close=px,
                volume=5000000, final=True), t[:10])
def test_eod_close_break_exit(tmp_path):
    """收盘跌破支撑 → 次日开盘卖单 + 可卖数量约束。"""
    c = _conn(tmp_path)
    engs = ensure_strategy_engines(c)
    rows = _uptrend()
    prev_high = max(D(r[2]) for r in rows)
    agg = ("2026-12-01", str(prev_high-D("1")), str(prev_high+D("2")),
           str(prev_high-D("1")), str(prev_high+D("1.5")), 9000000)
    run_daily_strategies(c, engs, {"600176.SH": rows},
                         {"600176.SH": agg}, "2026-12-01",
                         D(str(prev_high+D("1.2"))), "run-1")
    # decision=12-01 收盘 → 最早 12-02 09:31 成交；喂单价必须用订单实际限价
    limit_px = D(c.execute(
        "SELECT limit_price FROM paper_order WHERE side='buy'").fetchone()[0])
    _fill_buy(engs, "600176.SH", "2026-12-02T09:31:00+08:00", limit_px)
    # 12-02 持仓；12-03 大跌跌破支撑 → 退出卖单（已过 T+1，可卖）
    rows2 = rows + [
        ("2026-12-02", str(prev_high+D("1.1")), str(prev_high+D("1.3")),
         str(prev_high+D("0.9")), str(prev_high+D("1.0")), 5000000),
        ("2026-12-03", str(prev_high-D("3")), str(prev_high-D("2")),
         str(prev_high-D("4")), str(prev_high-D("3.5")), 5000000)]
    r = eod_close_break_check(c, engs, {"600176.SH": rows2}, "2026-12-03",
                              D(str(prev_high-D("3.4"))))
    assert r["exits"] >= 1
    sells = c.execute("SELECT COUNT(*) FROM paper_order WHERE side='sell'").fetchone()[0]
    assert sells == 1


def test_intraday_break_t1_block(tmp_path):
    """盘中跌破但 T+1 无可卖 → 不卖出（今日新买拦截）。"""
    c = _conn(tmp_path)
    engs = ensure_strategy_engines(c)
    rows = _uptrend()
    prev_high = max(D(r[2]) for r in rows)
    agg = ("2026-12-01", str(prev_high-D("1")), str(prev_high+D("2")),
           str(prev_high-D("1")), str(prev_high+D("1.5")), 9000000)
    run_daily_strategies(c, engs, {"600176.SH": rows},
                         {"600176.SH": agg}, "2026-12-01",
                         D(str(prev_high+D("1.2"))), "run-1")
    anchor = D(str(prev_high + D("1.2")))
    atr = D("0.5")
    bars = [("2026-12-01T10:00:00+08:00", anchor - D("0.3"), True),
            ("2026-12-01T10:01:00+08:00", anchor - D("1.0"), True)]
    fired = intraday_break_check(engs[STRATEGY_BREAKOUT], "600176.SH",
                                 anchor, atr, bars,
                                 "2026-12-01T10:01:00+08:00", conn=c)
    assert fired is False          # 今日买入 → 可卖 0 → 拦截
