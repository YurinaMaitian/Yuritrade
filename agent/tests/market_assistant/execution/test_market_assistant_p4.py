"""P4 验收测试：真实成交上报（确认制 + append-only + T+1）。"""
from decimal import Decimal
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant import real_portfolio as ma_real

DATE = "2026-12-04"


@pytest.fixture
def conn(tmp_path: Path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    yield c
    c.close()


def buy(qty=100, price="10.00", date=DATE, symbol="600176.SH", fee="5.00"):
    return ma_real.RealTradeInput(account_id="real-1", symbol=symbol, side="buy",
                                  quantity=qty, price=Decimal(price), fee=Decimal(fee),
                                  traded_date=date)


def sell(qty=100, price="10.50", date=DATE, symbol="600176.SH", fee="5.00"):
    return ma_real.RealTradeInput(account_id="real-1", symbol=symbol, side="sell",
                                  quantity=qty, price=Decimal(price), fee=Decimal(fee),
                                  traded_date=date)


# ---- REAL-001：未确认不入账、不更新持仓 ----
def test_real001_pending_not_applied(conn):
    tid = ma_real.create_pending(conn, buy())
    row = conn.execute("SELECT confirmed_at FROM real_trade WHERE trade_id = ?", (tid,)).fetchone()
    assert row["confirmed_at"] is None
    assert ma_real.available_real_qty(conn, "real-1", "600176.SH", DATE) == 0
    assert ma_real.list_trades(conn, "real-1") == []           # 未确认不出现在正式列表


# ---- REAL-001b：确认后入账、批次记 acquired_date ----
def test_real001b_confirm_updates_positions(conn):
    tid = ma_real.create_pending(conn, buy())
    ma_real.confirm_trade(conn, tid)
    assert ma_real.available_real_qty(conn, "real-1", "600176.SH", DATE) == 0   # 当日买不可当日卖
    assert ma_real.available_real_qty(conn, "real-1", "600176.SH", "2026-12-05") == 100
    trades = ma_real.list_trades(conn, "real-1")
    assert len(trades) == 1 and trades[0]["confirmed_by"] == "web-user"


# ---- REAL-002：append-only —— 无修改/删除入口，确认幂等 ----
def test_real002_append_only_and_idempotent_confirm(conn):
    tid = ma_real.create_pending(conn, buy())
    ma_real.confirm_trade(conn, tid)
    ma_real.confirm_trade(conn, tid)                            # 重复确认不重复入账
    assert len(ma_real.list_trades(conn, "real-1")) == 1
    # 模块不暴露 update/delete 入口
    assert not hasattr(ma_real, "update_trade")
    assert not hasattr(ma_real, "delete_trade")


# ---- REAL-T1：卖出不得超过可卖数量 ----
def test_real_t1_sell_limit(conn):
    t1 = ma_real.create_pending(conn, buy(qty=100, date="2026-12-01"))
    ma_real.confirm_trade(conn, t1)
    over = ma_real.create_pending(conn, sell(qty=200, date="2026-12-02"))
    with pytest.raises(ma_real.T1QuantityError):
        ma_real.confirm_trade(conn, over)
    ok = ma_real.create_pending(conn, sell(qty=100, date="2026-12-02"))
    ma_real.confirm_trade(conn, ok)                             # 恰好可卖数量通过
    assert ma_real.available_real_qty(conn, "real-1", "600176.SH", "2026-12-03") == 0


# ---- REAL-T1b：FIFO 批次消耗 ----
def test_real_t1_fifo_batches(conn):
    a = ma_real.create_pending(conn, buy(qty=100, price="9.00", date="2026-12-01"))
    ma_real.confirm_trade(conn, a)
    b = ma_real.create_pending(conn, buy(qty=100, price="11.00", date="2026-12-02"))
    ma_real.confirm_trade(conn, b)
    s = ma_real.create_pending(conn, sell(qty=150, date="2026-12-03"))
    ma_real.confirm_trade(conn, s)
    rows = conn.execute(
        "SELECT * FROM real_position WHERE account_id='real-1' AND symbol='600176.SH'"
        " ORDER BY acquired_date").fetchall()
    assert [(r["acquired_date"], r["quantity"]) for r in rows] == [("2026-12-02", 50)]


# ---- 审计留痕 ----
def test_real_audit_trail(conn):
    tid = ma_real.create_pending(conn, buy())
    ma_real.confirm_trade(conn, tid, confirmed_by="user-x")
    actions = [r["action"] for r in conn.execute("SELECT action FROM audit_log").fetchall()]
    assert "real_trade_pending" in actions and "real_trade_confirmed" in actions
    row = conn.execute("SELECT confirmed_by FROM real_trade WHERE trade_id = ?", (tid,)).fetchone()
    assert row["confirmed_by"] == "user-x"
