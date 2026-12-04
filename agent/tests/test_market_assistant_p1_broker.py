"""P1 验收测试：模拟盘账目正确性 Gate（规格 19 节 PT/PT-T1/PT-FEE/PT-CA/PT-REC）。

全部纯 fixture，无网络。每个测试对应验收矩阵条目编号。
"""
from decimal import Decimal
import pytest

from src.market_assistant.broker.engine import Bar, BrokerEngine, FeeModel, Lot, OrderRequest, PaperAccount

T2 = "2026-12-04T02:30:00+00:00"   # decision_ts（信号时刻）
T3 = "2026-12-04T02:31:00+00:00"   # 信号后第一根 bar
DATE = "2026-12-04"


def make_engine(cash="100000", rule=None, ratio="0.05"):
    acct = PaperAccount("acct-1", Decimal(cash))
    return acct, BrokerEngine(acct, max_order_volume_ratio=Decimal(ratio),
                              rule_lookup=rule or (lambda s, d: {"t1": True, "lot": 100}))


def bar(ts=T3, low="9.80", high="10.20", close="10.00", volume=1_000_000, **kw):
    return Bar(symbol="600176.SH", source_ts=ts, open=Decimal("10.00"), high=Decimal(high),
               low=Decimal(low), close=Decimal(close), volume=volume, **kw)


def test_pt001_decision_ts_anchor():
    acct, eng = make_engine()
    o = eng.submit(OrderRequest("c1", "600176.SH", "buy", 100, "limit", Decimal("10.10"), T2), DATE)
    assert eng.on_bar(bar(ts=T2), DATE) == [] and o.status == "open"
    fills = eng.on_bar(bar(), DATE)
    assert len(fills) == 1 and fills[0].price == Decimal("10.10") and o.status == "filled"


def test_pt002_limit_up_down():
    _, eng = make_engine()
    eng.submit(OrderRequest("c1", "600176.SH", "buy", 100, "limit", Decimal("11.00"), T2), DATE)
    assert eng.on_bar(bar(close="11.00", limit_up=Decimal("11.00"), low="10.90", high="11.00"), DATE) == []
    acct2, eng2 = make_engine()
    acct2.lots.add(Lot("L1", "600176.SH", 100, Decimal("10.00"), "2026-12-01"))
    eng2.submit(OrderRequest("s1", "600176.SH", "sell", 100, "limit", Decimal("9.00"), T2), DATE)
    assert eng2.on_bar(bar(close="9.00", limit_down=Decimal("9.00"), low="9.00", high="9.10"), DATE) == []


def test_pt003_halt_zero_volume():
    acct, eng = make_engine()
    eng.submit(OrderRequest("c1", "600176.SH", "buy", 100, "limit", Decimal("10.10"), T2), DATE)
    assert eng.on_bar(bar(volume=0), DATE) == []
    acct.lots.add(Lot("L1", "600176.SH", 100, Decimal("10.00"), "2026-12-01"))
    assert acct.reconcile({})["valuation_incomplete"] is True


def test_pt004_shared_volume_budget():
    acct, eng = make_engine(cash="2000000", ratio="0.05")  # 预算 50,000 股，现金不约束
    eng.submit(OrderRequest("c1", "600176.SH", "buy", 40000, "limit", Decimal("10.10"), T2), DATE)
    eng.submit(OrderRequest("c2", "600176.SH", "buy", 40000, "limit", Decimal("10.10"), T2), DATE)
    fills = eng.on_bar(bar(), DATE)
    assert sum(f.quantity for f in fills) <= 50000
    assert fills[0].quantity == 40000 and fills[1].quantity == 10000  # 到达顺序消耗


def test_pt005_idempotency():
    acct, eng = make_engine()
    r = OrderRequest("c1", "600176.SH", "buy", 100, "limit", Decimal("10.10"), T2)
    assert eng.submit(r, DATE).order_id == eng.submit(r, DATE).order_id


def test_pt006_partial_fill_then_cancel():
    acct, eng = make_engine(cash="500000", ratio="0.05")
    o = eng.submit(OrderRequest("c1", "600176.SH", "buy", 40000, "limit", Decimal("10.10"), T2), DATE)
    fills = eng.on_bar(bar(volume=200_000), DATE)     # 预算 10,000
    assert fills and fills[0].quantity == 10000 and o.status == "open" and o.remaining == 30000
    eng.on_bar(bar(volume=0), DATE)
    eng.cancel("c1")
    assert o.status == "canceled" and o.filled_qty == 10000 and o.fee_total > 0


def test_pt007_sequential_funding():
    acct, eng = make_engine(cash="9000")   # 买不起 100 股 @100（需 ~10005）
    acct.lots.add(Lot("L1", "600176.SH", 100, Decimal("10.00"), "2026-12-01"))
    eng.submit(OrderRequest("b1", "600176.SH", "buy", 100, "limit", Decimal("100.00"), T2), DATE)
    eng.submit(OrderRequest("s1", "600176.SH", "sell", 100, "limit", Decimal("9.90"), T2), DATE)
    fills = eng.on_bar(bar(), DATE)
    buy = [o for o in acct.orders.values() if o.client_order_id == "b1"][0]
    sell = [o for o in acct.orders.values() if o.client_order_id == "s1"][0]
    assert buy.status == "rejected" and sell.status == "filled"   # 卖出回款不得为更早买单垫付
    assert [f.order_id for f in fills] == [sell.order_id]


def test_ptfee001_min_commission_once_per_order():
    fm = FeeModel()
    fees = fm.settle("buy", [Decimal("2000.00"), Decimal("2000.00")])
    assert fees == [Decimal("4.40"), Decimal("0.60")]        # 总额 = max(5, 1.20) = 5.00
    assert fm.settle("buy", [Decimal("20000.00")]) == [Decimal("6.00")]
    assert fm.settle("buy", [Decimal("20000.00"), Decimal("20000.00")]) == [Decimal("6.00"), Decimal("6.00")]


def test_ptfee002_decimal_precision():
    acct, eng = make_engine()
    eng.submit(OrderRequest("c1", "600176.SH", "buy", 100, "limit", Decimal("10.33"), T2), DATE)
    eng.on_bar(bar(low="10.00"), DATE)
    assert acct.cash == Decimal("98962.00")                   # 100000 - 1033 - 5
    rec = acct.reconcile({"600176.SH": Decimal("10.33")})
    assert rec["cash_ok"] and rec["nav"] == Decimal("99995.00")


def test_ptt1001_t1_same_day_sell_blocked():
    acct, eng = make_engine()
    eng.submit(OrderRequest("c1", "600176.SH", "buy", 100, "limit", Decimal("10.10"), T2), DATE)
    eng.on_bar(bar(), DATE)
    o = eng.submit(OrderRequest("s1", "600176.SH", "sell", 100, "limit", Decimal("10.00"), T2), DATE)
    assert o.status == "rejected" and "T+1" in o.reject_reason


def test_ptt1002_t1_batch_mixed_lots():
    acct, eng = make_engine()
    acct.lots.add(Lot("L1", "600176.SH", 100, Decimal("9.50"), "2026-12-01"))
    eng.submit(OrderRequest("c1", "600176.SH", "buy", 100, "limit", Decimal("10.10"), T2), DATE)
    eng.on_bar(bar(), DATE)
    assert acct.lots.available("600176.SH", DATE) == 100
    assert eng.submit(OrderRequest("s1", "600176.SH", "sell", 100, "limit", Decimal("10.00"), T2), DATE).status == "open"
    bad = eng.submit(OrderRequest("s2", "600176.SH", "sell", 200, "limit", Decimal("10.00"), T2), DATE)
    assert bad.status == "rejected"


def test_ptt1003_unknown_rule_etf_blocked():
    _, eng = make_engine(rule=lambda s, d: None)
    o = eng.submit(OrderRequest("c1", "515880.SH", "buy", 100, "limit", Decimal("1.50"), T2), DATE)
    assert o.status == "rejected" and "未知证券规则" in o.reject_reason


def test_ptca001_cash_dividend_fixture():
    acct, eng = make_engine()
    acct.lots.add(Lot("L1", "600176.SH", 100, Decimal("9.50"), "2026-12-01"))
    eng.flag_corporate_action("600176.SH", "price_jump_unexplained")
    o = eng.submit(OrderRequest("c1", "600176.SH", "buy", 100, "limit", Decimal("10.10"), T2), DATE)
    assert o.status == "rejected"
    eng.resolve_corporate_action("600176.SH", {"type": "cash_dividend", "per_share": "0.5"})
    assert acct.cash == Decimal("100050.00")
    assert acct.reconcile({"600176.SH": Decimal("10.00")})["valuation_incomplete"] is False


def test_ptca002_unexplained_jump_fail_closed():
    acct, eng = make_engine()
    acct.lots.add(Lot("L1", "600176.SH", 100, Decimal("9.50"), "2026-12-01"))
    eng.flag_corporate_action("600176.SH", "unexplained_jump_>11pct")
    assert acct.reconcile({"600176.SH": Decimal("10.60")})["valuation_incomplete"] is True
    o = eng.submit(OrderRequest("c1", "600176.SH", "sell", 100, "limit", Decimal("10.60"), T2), DATE)
    assert o.status == "rejected"


def test_ptrec001_recovery_idempotent(tmp_path):
    from src.market_assistant import db as ma_db
    from src.market_assistant.broker import store as ma_store
    conn = ma_db.open_db(tmp_path / "assistant.db")
    acct, eng = make_engine(cash="500000")
    eng.submit(OrderRequest("c1", "600176.SH", "buy", 40000, "limit", Decimal("10.10"), T2), DATE)
    eng.on_bar(bar(volume=200_000), DATE)          # 部分成交 10000
    ma_store.save_account(conn, acct)
    acct2 = ma_store.load_account(conn, "acct-1")
    assert acct2.cash == acct.cash
    o_open = [o for o in acct2.orders.values() if o.status == "open"]
    assert len(o_open) == 1 and o_open[0].filled_qty == 10000
    eng2 = BrokerEngine(acct2)
    again = eng2.submit(OrderRequest("c1", "600176.SH", "buy", 40000, "limit", Decimal("10.10"), T2), DATE)
    assert again.order_id == o_open[0].order_id and len(acct2.orders) == 1


def test_ptrec002_independent_reconcile():
    acct, eng = make_engine()
    acct.lots.add(Lot("L1", "600176.SH", 100, Decimal("9.50"), "2026-12-01"))
    eng.submit(OrderRequest("c1", "600176.SH", "buy", 100, "limit", Decimal("10.10"), T2), DATE)
    eng.on_bar(bar(), DATE)
    eng.submit(OrderRequest("s1", "600176.SH", "sell", 100, "limit", Decimal("10.20"), T2), DATE)
    eng.on_bar(bar(ts="2026-12-04T02:32:00+00:00", low="10.00", high="10.30"), DATE)
    rec = acct.reconcile({"600176.SH": Decimal("10.20")})
    assert rec["cash_ok"] is True
    # 卖的是旧仓；今日买入的 100 股 T+1 锁定仍在持仓 → NAV = 现金 + 100×10.20
    assert acct.lots.total_qty("600176.SH") == 100
    assert rec["nav"] == rec["cash"] + Decimal("1020.00")
