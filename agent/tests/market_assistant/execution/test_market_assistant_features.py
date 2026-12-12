"""日线特征：MA/区间位置/量比，样本不足返回 None（不猜）。"""
from decimal import Decimal
from src.market_assistant.daily_features import ma, range_position, rvol, market_context


def test_ma_and_sample_insufficiency():
    closes = [Decimal(str(10 + i * 0.1)) for i in range(30)]
    assert ma(closes, 20) is not None
    assert ma(closes[:19], 20) is None        # 样本不足不猜
    assert ma(closes, 5, idx=2) is None
    m5 = ma(closes, 5)
    assert m5 is not None and m5 > Decimal("10")


def test_range_position_and_rvol():
    closes = [Decimal("10")] * 58 + [Decimal("8"), Decimal("12")]
    pos = range_position(closes, 60)
    assert pos is not None and pos == Decimal("1")     # 收盘=区间最高
    vols = [1000] * 20 + [3000]
    r = rvol(vols, 20)
    assert r is not None and abs(r - Decimal("3")) < Decimal("0.01")
    assert rvol([1, 2], 20) is None


def test_market_context_honest_none():
    ctx = market_context([Decimal(str(10 + i * 0.1)) for i in range(30)], [1000] * 30, "2026-12-04")
    assert ctx["ma20"] is not None and ctx["ma250"] is None   # 250 样本不足
    assert ctx["vs_ma20"] in ("above", "below")
    empty = market_context([], [], "2026-12-04")
    assert empty == {"day": "2026-12-04"}
