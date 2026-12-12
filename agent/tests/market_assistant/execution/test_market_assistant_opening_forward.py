"""opening_behavior_v1 forward 接线测试（v53）。

fixture 造 30 个自然日（≈21 个交易日）akshare_daily 历史：
  每日 3 根 open_5m 桶 bar（各 5 万股 → 开盘桶 15 万）+ 1 根收盘 bar。
覆盖：放量高开触发 / 检查点前拒 / 反向只观察 / 每日幂等。
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.broker.engine import Bar, BrokerEngine, PaperAccount
from src.market_assistant.config import AssistantConfig
from src.market_assistant.forward import ForwardRunner
from src.market_assistant.pipeline import ForwardLoop

SYM = "600176.SH"
DAY = "2026-12-01"
SID = "opening_behavior_v1"


def _ins(conn, sym, ts, o, h, l, c, v):
    conn.execute(
        "INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high, low, close,"
        " volume, price_caliber, is_final) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (sym, "akshare_daily", ts, str(o), str(h), str(l), str(c), str(v), "raw", 1))


def add_daily_history(conn, sym, base="10.0", n_days=30, open_vol=50000):
    px = Decimal(base)
    d = date(2026, 11, 30)
    added = 0
    while added < 22:
        if d.weekday() < 5:
            ds = d.isoformat()
            for hhmm in ("09:31", "09:32", "09:33"):
                _ins(conn, sym, f"{ds}T{hhmm}:00+08:00", px, px, px, px, open_vol)
            _ins(conn, sym, f"{ds}T15:00:00+08:00", px,
                 str(px + Decimal("0.1")), str(px - Decimal("0.1")), px, 1000000)
            added += 1
        d -= timedelta(days=1)
    conn.commit()


@pytest.fixture
def env(tmp_path):
    conn = ma_db.open_db(tmp_path / "opening.db")   # open_db 收 Path，不收 str
    add_daily_history(conn, SYM)
    acct = PaperAccount("acc_opening", Decimal("100000"))
    eng = BrokerEngine(acct, order_ttl_minutes=15)
    loop = ForwardLoop(conn, eng, AssistantConfig())
    fr = ForwardRunner(conn, AssistantConfig(), eng, loop, playbook="opening")
    return conn, acct, eng, fr


def _bar(ts, o, h, l, c, v):
    return Bar(symbol=SYM, source_ts=ts,
               open=Decimal(str(o)), high=Decimal(str(h)),
               low=Decimal(str(l)), close=Decimal(str(c)), volume=v)


def _step(fr, hhmm, o, h, l, c, v):
    ts = f"{DAY}T{hhmm}:00+08:00"
    fr.step(ts, {SYM: _bar(ts, o, h, l, c, v)})


def _orders(conn):
    return conn.execute("SELECT * FROM paper_order WHERE symbol=?", (SYM,)).fetchall()


def _stages(conn):
    return {r["stage"] for r in conn.execute(
        "SELECT stage FROM strategy_funnel_daily WHERE strategy_id=?", (SID,))}


def test_gap_up_volume_triggers_buy(env):
    conn, acct, eng, fr = env
    # 09:31-09:35：开 10.20（昨收 10.00 → +2% 缺口），开盘桶每根 40 万股（rvol≈13）
    for hhmm in ("09:31", "09:32", "09:33", "09:34", "09:35"):
        _step(fr, hhmm, "10.20", "10.30", "10.15", "10.28", 400000)
    assert _orders(conn) == []
    # 09:47 过 09:45 检查点 → 触发限价买单
    _step(fr, "09:47", "10.26", "10.31", "10.22", "10.30", 300000)
    orders = _orders(conn)
    assert len(orders) == 1
    o = orders[0]
    assert o["side"] == "buy"
    assert Decimal(o["limit_price"]) >= Decimal("10.20")
    assert o["signal_id"]
    assert {"feature_ready", "setup", "trigger", "entry_plan", "order"} <= _stages(conn)


def test_pre_checkpoint_no_signal(env):
    conn, acct, eng, fr = env
    for hhmm in ("09:31", "09:32", "09:33", "09:40", "09:44"):
        _step(fr, hhmm, "10.20", "10.30", "10.15", "10.28", 400000)
    assert _orders(conn) == []
    assert _stages(conn) == set()   # 检查点前 scan 拒绝，漏斗零记录


def test_reverse_gap_observe_only(env):
    conn, acct, eng, fr = env
    for hhmm in ("09:31", "09:32", "09:33", "09:34", "09:35"):
        _step(fr, hhmm, "9.80", "9.85", "9.70", "9.78", 400000)   # 低开 -2%
    _step(fr, "09:47", "9.79", "9.82", "9.75", "9.80", 300000)
    assert _orders(conn) == []
    st = _stages(conn)
    assert "feature_ready" in st and "setup" in st
    assert "trigger" not in st   # 反向只观察


def test_one_evaluation_per_day(env):
    conn, acct, eng, fr = env
    for hhmm in ("09:31", "09:32", "09:33", "09:34", "09:35"):
        _step(fr, hhmm, "10.20", "10.30", "10.15", "10.28", 400000)
    _step(fr, "09:47", "10.26", "10.31", "10.22", "10.30", 300000)
    _step(fr, "09:48", "10.30", "10.32", "10.27", "10.31", 200000)
    _step(fr, "10:05", "10.31", "10.33", "10.29", "10.32", 150000)
    assert len(_orders(conn)) == 1   # 幂等：当日不再评估
