"""P3 验收测试：前向推进循环 + 限额约束 + NAV 快照 + 数据面查询。"""
from decimal import Decimal
from pathlib import Path
import uuid

import pytest

from src.market_assistant import db as ma_db
from src.market_assistant import pipeline as ma_pipe
from src.market_assistant import signals as ma_signals
from src.market_assistant.broker.engine import Bar, BrokerEngine, PaperAccount
from src.market_assistant.config import AssistantConfig

DATE = "2026-12-04"
T2 = "2026-12-04T02:30:00+00:00"


@pytest.fixture
def env(tmp_path: Path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    acct = PaperAccount("acct-1", Decimal("100000"))
    eng = BrokerEngine(acct)
    loop = ma_pipe.ForwardLoop(conn, eng, AssistantConfig())
    # 造证据链：文档 → 事件 → 信号（+1）
    doc_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO official_document(doc_id, source_id, source_url, sha256, path,"
        " content_type, published_at, title, fetched_at, dedup_key) VALUES"
        " (?,?,?,?,?,?,?,?,?,?)",
        (doc_id, "fixture", "http://x/1", "a" * 64, str(tmp_path / "e.html"),
         "text/html", DATE, "t", ma_db.utcnow(), "dk1"))
    conn.execute(
        "INSERT INTO document_event(event_id, doc_id, symbol, event_type, importance,"
        " half_life_minutes, title, published_at, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        ("ev1", doc_id, "600176.SH", "earnings", "high", 7200, "t", DATE, ma_db.utcnow()))
    conn.commit()
    sid = ma_signals.create_signal(conn, "ev1", doc_id, "600176.SH", 1,
                                   Decimal("0.6"), "test", "CHEAP_MODEL")
    return conn, acct, eng, loop, sid


def test_e2e_signal_to_fill_to_nav(env):
    conn, acct, eng, loop, sid = env
    # 信号 +1，参考价 10.00：限额下单 ≤ 5% NAV = 5000 元 → 400 股（取整手）
    cid = loop.on_signal(sid, DATE, Decimal("10.00"), decision_ts=T2)
    assert cid == f"sig:{sid}"
    order = [o for o in acct.orders.values()][0]
    assert order.quantity == 500 and order.side == "buy"   # 5% NAV = 5000 元 = 500 股
    # 撮合成交
    fills = eng.on_bar(Bar(symbol="600176.SH", source_ts="2026-12-04T02:31:00+00:00",
                           open=Decimal("10"), high=Decimal("10.1"), low=Decimal("9.9"),
                           close=Decimal("10"), volume=1_000_000), DATE)
    assert len(fills) == 1 and fills[0].quantity == 500
    # 收盘：NAV 快照 + 持久化
    rec = loop.end_of_day(DATE, {"600176.SH": Decimal("10.00")})
    assert rec["valuation_incomplete"] is False
    row = conn.execute("SELECT * FROM nav_snapshot WHERE at = ?", (DATE,)).fetchone()
    assert row is not None and Decimal(row["nav"]) == rec["nav"]
    # 数据面：signal ↔ order 关联可查
    linked = conn.execute("SELECT signal_id FROM paper_order WHERE order_id = ?",
                          (order.order_id,)).fetchone()
    assert linked["signal_id"] == sid


def test_single_order_cap(env):
    conn, acct, eng, loop, sid = env
    loop.on_signal(sid, DATE, Decimal("10.00"))
    order = [o for o in acct.orders.values()][0]
    value = order.quantity * 10
    assert value <= Decimal("100000") * Decimal("0.05") + Decimal("100")  # 取整手余量


def test_gross_exposure_cap_blocks(env):
    conn, acct, eng, loop, sid = env
    from src.market_assistant.broker.engine import Lot
    # 预置 5000 股市值（50% NAV，已达 gross 上限）
    acct.lots.add(Lot("L0", "600176.SH", 5000, Decimal("10.00"), "2026-12-01"))
    with pytest.raises(ma_pipe.LimitBlocked):
        loop.check_buy_limits("600176.SH", Decimal("10.00"), DATE)


def test_sell_signal_uses_sellable_only(env):
    conn, acct, eng, loop, sid = env
    from src.market_assistant.broker.engine import Lot
    acct.lots.add(Lot("L1", "600176.SH", 300, Decimal("9.00"), "2026-12-01"))
    acct.lots.add(Lot("L2", "600176.SH", 200, Decimal("9.00"), DATE))   # 今日仓不可卖
    conn.execute("UPDATE signal SET direction = -1 WHERE signal_id = ?", (sid,))
    conn.commit()
    cid = loop.on_signal(sid, DATE, Decimal("9.50"))
    assert cid is not None
    order = [o for o in acct.orders.values()][0]
    assert order.side == "sell" and order.quantity == 300


def test_direction_zero_no_action(env):
    conn, acct, eng, loop, sid = env
    conn.execute("UPDATE signal SET direction = 0 WHERE signal_id = ?", (sid,))
    conn.commit()
    assert loop.on_signal(sid, DATE, Decimal("10.00")) is None
    assert len(acct.orders) == 0


def test_eod_cash_mismatch_blocks(env):
    conn, acct, eng, loop, sid = env
    # 伪造账本条目：重放现金 ≠ 运行时现金（模拟账目不一致）
    from src.market_assistant.broker.engine import LedgerEntry
    acct.ledger.append(LedgerEntry("fake", Decimal("1"), Decimal("100001")))
    with pytest.raises(ArithmeticError):
        loop.end_of_day(DATE, {"600176.SH": Decimal("10.00")})
    row = conn.execute("SELECT * FROM audit_log WHERE action = 'eod_blocked_cash_mismatch'").fetchone()
    assert row is not None      # 阻断且留审计
