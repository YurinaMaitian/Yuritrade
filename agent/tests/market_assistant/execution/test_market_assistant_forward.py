"""R3 前向 runner：脚本时钟驱动、EOD 对账、阻断冻结、Playbook 日扫。"""
from decimal import Decimal
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.forward import ForwardRunner
from src.market_assistant.broker.engine import Bar, BrokerEngine, PaperAccount
from src.market_assistant.pipeline import ForwardLoop
from src.market_assistant.config import AssistantConfig


def add_daily(conn, sym, days, base=10.0, vol=1_000_000):
    for i in range(days):
        d = f"2026-11-{i+1:02d}"
        conn.execute("INSERT OR REPLACE INTO minute_bar(symbol, source, bar_end_ts, open, high, low, close, volume, price_caliber, is_final) VALUES (?,?,?,?,?,?,?,?, 'raw', 1)",
                     (sym, "akshare_daily", f"{d}T15:00:00+08:00", str(base), str(base*1.01),
                      str(base*0.99), str(base), str(vol)))


@pytest.fixture
def env(tmp_path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    for d, o in [("2026-12-01",1),("2026-12-02",1),("2026-12-03",1)]:
        ma_db.insert_calendar_day(conn, d, "cn_a", bool(o), "fixture")
    add_daily(conn, "600176.SH", 25)
    acct = PaperAccount("fwd-1", Decimal("100000"))
    eng = BrokerEngine(acct, order_ttl_minutes=15)
    loop = ForwardLoop(conn, eng, AssistantConfig())
    fr = ForwardRunner(conn, AssistantConfig(), eng, loop, playbook="big_yang")
    return conn, acct, eng, fr


def _bar(ts, o="10", h="10.1", l="9.9", c="10.0", v="1000000"):
    return Bar(symbol="600176.SH", source_ts=ts, open=Decimal(o), high=Decimal(h),
               low=Decimal(l), close=Decimal(c), volume=int(v))


def test_forward_two_days_eod_and_playbook(env):
    conn, acct, eng, fr = env
    # day1：平淡分钟 bar + 一根大阳日线条件由分钟聚合
    fr.step("2026-12-01T09:31:00+08:00", {"600176.SH": _bar("2026-12-01T09:31:00+08:00")})
    fr.note_prices({"600176.SH": _bar("2026-12-01T09:31:00+08:00")})
    fr.step("2026-12-01T15:00:00+08:00", {"600176.SH": _bar("2026-12-01T15:00:00+08:00")})
    fr.note_prices({"600176.SH": _bar("2026-12-01T15:00:00+08:00")})
    assert fr.state.sessions == 1
    # 当日 forward 分钟 bar 落库（_daily_hist 聚合用）
    conn.execute("INSERT OR REPLACE INTO minute_bar(symbol, source, bar_end_ts, open, high, low, close, volume, price_caliber, is_final) VALUES ('600176.SH','akshare_forward','2026-12-01T15:00:00+08:00','10.0','10.9','9.95','10.8','3000000','raw',1)")
    conn.commit()
    fr._eod("2026-12-01")   # 手动补一次日扫（大阳线 t0 进历史；确认需 3 日，暂不出信号）
    assert fr.state.playbook_signals == 0
    # day2 推进：step 跨日触发 day1 的 EOD
    fr.step("2026-12-02T09:31:00+08:00", {"600176.SH": _bar("2026-12-02T09:31:00+08:00")})
    fr.note_prices({"600176.SH": _bar("2026-12-02T09:31:00+08:00")})
    assert fr.state.sessions == 3      # 15:00 自动 + 手动 + 跨日
    assert fr.state.blocked is False
    # nav_snapshot 按日幂等（同日多次 EOD 覆盖同一行）
    navs = conn.execute("SELECT nav FROM nav_snapshot WHERE at='2026-12-01'").fetchone()
    assert navs is not None and Decimal(navs["nav"]) == Decimal("100000")


def test_forward_eod_block_freezes(env):
    conn, acct, eng, fr = env
    from src.market_assistant.broker.engine import LedgerEntry
    acct.ledger.append(LedgerEntry("fake", Decimal("1"), Decimal("100001")))  # 污染
    with pytest.raises(ArithmeticError):
        fr._eod("2026-12-01")
    assert fr.state.blocked is True
    row = conn.execute("SELECT * FROM audit_log WHERE action='forward_eod_blocked'").fetchone()
    assert row is not None
