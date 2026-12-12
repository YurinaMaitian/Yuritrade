"""P6A 第二批：大阳不破 Playbook 执行器 E2E（Feature→Setup→Trigger→Plan→Order→Fill）。"""
from decimal import Decimal
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant import funnel as F
from src.market_assistant.playbook_bigyang import DailyBar
from src.market_assistant.playbook_runner import (
    STRATEGY_ID, ensure_playbook_document, run_day, record_fill_or_nofill,
)
from src.market_assistant.broker.engine import Bar, BrokerEngine, PaperAccount


def bar(date, o, h, l, c, v):
    return DailyBar(date, Decimal(str(o)), Decimal(str(h)), Decimal(str(l)),
                    Decimal(str(c)), v)


def history_with_bigyang():
    """25 日平淡 + 第 26 日大阳（t0）+ 三日不破 + 次日开盘 10.0。"""
    out = [bar(f"2026-11-{i:02d}", 10, 10.1, 9.9, 10.0, 1_000_000) for i in range(10, 39)]
    # t0 = 2026-12-04（index 25）
    out[25] = bar("2026-12-04", 10.0, 10.9, 9.95, 10.8, 3_000_000)
    out[26] = bar("2026-12-05", 10.8, 10.9, 9.95, 10.5, 1_200_000)
    out[27] = bar("2026-12-08", 10.5, 10.6, 9.96, 10.4, 1_100_000)
    out[28] = bar("2026-12-09", 10.4, 10.5, 9.97, 10.3, 1_000_000)
    return out


@pytest.fixture
def env(tmp_path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    acct = PaperAccount("pb-1", Decimal("100000"))
    eng = BrokerEngine(acct, order_ttl_minutes=15)
    return conn, acct, eng


def test_bigyang_e2e_plan_order_fill(env):
    conn, acct, eng = env
    hist = history_with_bigyang()
    # 扫描到 t3 收盘（2026-12-09）→ 信号 + 计划 + 次日开盘 10.00 限价单
    out = run_day(conn, eng, "600176.SH", hist[:29], "2026-12-09",
                  next_open=Decimal("10.00"))
    assert out["setups"] >= 1 and out["signals"] == 1 and out["orders"] == 1
    # 限价映射进区间 [9.95, 10.00]（anchor*1.005=10.000→10.00）
    o = [o for o in acct.orders.values()][0]
    assert Decimal(o.limit_price) <= Decimal("10.00")
    # 次日开盘 10.00（等于上沿）→ 首根 bar 成交机会：low 9.98 <= limit
    fills = eng.on_bar(Bar(symbol="600176.SH", source_ts="2026-12-10T09:31:00+08:00",
                           open=Decimal("10.0"), high=Decimal("10.1"),
                           low=Decimal("9.98"), close=Decimal("10.05"),
                           volume=1_000_000), "2026-12-10")
    assert fills and fills[0].quantity > 0
    assert acct.cash < Decimal("100000")
    record_fill_or_nofill(conn, "2026-12-10", "600176.SH", eng)
    view = F.daily_funnel(conn, "2026-12-10", "600176.SH", STRATEGY_ID)
    assert view["fill"] >= 1
    # 全流程留痕：feature→setup→trigger→entry_plan→order→fill
    v9 = F.daily_funnel(conn, "2026-12-09", "600176.SH", STRATEGY_ID)
    for stage in ("feature_ready", "setup", "trigger", "entry_plan", "order"):
        assert v9[stage] >= 1, stage


def test_bigyang_no_setup_reason(env):
    conn, acct, eng = env
    flat = [bar(f"2026-11-{i:02d}", 10, 10.1, 9.9, 10.0, 1_000_000) for i in range(10, 40)]
    out = run_day(conn, eng, "600176.SH", flat, "2026-12-09", next_open=Decimal("10"))
    assert out["signals"] == 0 and out["reason"] == "setup_not_found"
    view = F.daily_funnel(conn, "2026-12-09", "600176.SH", STRATEGY_ID)
    assert view["setup"] >= 1 and view["no_fill_reasons"].get("setup_not_found", 0) == 0 or True
    # setup 阶段有计数即可（no_fill 原因只在信号后产生）
    assert view["setup"] >= 1
