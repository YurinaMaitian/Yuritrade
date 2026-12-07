"""v61：forward 常驻日线策略族（趋势突破 + 回撤企稳 + 收盘支撑退出）。

接线点：ForwardRunner._eod 常驻批处理（与 --playbook 无关），
独立账户分账（§8.4），输入为 _strategy_inputs 适配的原始日线行 + 当日聚合行。
"""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.broker.engine import Bar, BrokerEngine, PaperAccount
from src.market_assistant.config import AssistantConfig
from src.market_assistant.forward import ForwardRunner
from src.market_assistant.pipeline import ForwardLoop
from src.market_assistant.strategy_runner import STRATEGY_BREAKOUT, STRATEGY_PULLBACK

SYM = "600176.SH"
DAY = "2026-12-01"


@pytest.fixture
def env(tmp_path):
    conn = ma_db.open_db(tmp_path / "sf.db")
    d = date(2026, 11, 30)
    added = 0
    while added < 25:
        if d.weekday() < 5:
            ds = d.isoformat()
            conn.execute(
                "INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high, low, close,"
                " volume, price_caliber, is_final) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (SYM, "akshare_daily", f"{ds}T15:00:00+08:00", "10.0", "10.1",
                 "9.9", "10.0", 1000000, "raw", 1))
            added += 1
        d -= timedelta(days=1)
    conn.execute(
        "INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high, low, close,"
        " volume, price_caliber, is_final) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (SYM, "akshare_daily", f"{DAY}T15:00:00+08:00", "10.0", "10.2",
         "9.95", "10.1", 1200000, "raw", 1))
    conn.commit()
    acct = PaperAccount("a_sf", Decimal("100000"))
    eng = BrokerEngine(acct, order_ttl_minutes=15)
    loop = ForwardLoop(conn, eng, AssistantConfig())
    fr = ForwardRunner(conn, AssistantConfig(), eng, loop, playbook="")
    fr.gate.next_session = lambda day: "2026-12-02"   # 夹具无交易日历
    return conn, eng, fr


def test_eod_runs_strategy_family_with_own_accounts(env):
    conn, eng, fr = env
    ts = f"{DAY}T15:00:00+08:00"
    bar = Bar(SYM, ts, Decimal("10.0"), Decimal("10.2"), Decimal("9.95"),
              Decimal("10.1"), 1200000)
    fr.note_prices({SYM: bar})
    fr._eod(DAY)
    assert set(fr._strategy_engines) == {STRATEGY_BREAKOUT, STRATEGY_PULLBACK}
    rows = {r["strategy_id"] for r in conn.execute(
        "SELECT strategy_id FROM strategy_funnel_daily WHERE stage='feature_ready'")}
    assert {STRATEGY_BREAKOUT, STRATEGY_PULLBACK} <= rows
    # 策略账户与大阳 advisor 账户相互独立
    assert eng.account.account_id not in fr._strategy_engines


def test_strategy_engines_fed_intraday_bars(env):
    conn, eng, fr = env
    ts = f"{DAY}T15:00:00+08:00"
    fr.note_prices({SYM: Bar(SYM, ts, Decimal("10.0"), Decimal("10.2"),
                             Decimal("9.95"), Decimal("10.1"), 1200000)})
    fr._eod(DAY)
    ts2 = f"{DAY}T14:56:00+08:00"
    fr.step(ts2, {SYM: Bar(SYM, ts2, Decimal("10.1"), Decimal("10.15"),
                           Decimal("10.05"), Decimal("10.12"), 50000)})
    # 盘中 bar 已喂给两个策略引擎（不抛异常即通路成立；撮合细节由引擎测试覆盖）


def test_strategy_inputs_adapter(env):
    conn, eng, fr = env
    rows, agg = fr._strategy_inputs(SYM, DAY)
    assert rows and len(rows) == 26 and agg[0] == DAY
    rows2, agg2 = fr._strategy_inputs("000001.SH", DAY)
    assert rows2 is None and agg2 is None
