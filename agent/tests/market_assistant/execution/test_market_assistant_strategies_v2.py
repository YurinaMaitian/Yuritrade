"""策略族补三验收：trend_breakout / pullback_reversion / support_break_exit。

全部无前视断言：信号只用当日及之前已完成 bar；样本不足不猜。
"""

from __future__ import annotations

from decimal import Decimal

from src.market_assistant.playbook_bigyang import DailyBar
from src.market_assistant import playbook_breakout as brk
from src.market_assistant import playbook_pullback as plb
from src.market_assistant import playbook_support_exit as sbe


def bar(date, o, h, l, c, v=1_000_000):
    return DailyBar(date=date, open=Decimal(str(o)), high=Decimal(str(h)),
                    low=Decimal(str(l)), close=Decimal(str(c)), volume=v)


def _base_uptrend(n=40, start=10.0, step=0.1, v=1_000_000):
    """稳步上升 40 日（MA20/MA50 样本充足，斜率为正）。"""
    out = []
    for i in range(n):
        c = start + i * step
        out.append(bar(f"2026-10-{i+1:02d}" if i < 31 else f"2026-11-{i-30:02d}",
                       c - 0.05, c + 0.10, c - 0.10, c, v))
    return out


# ---------------------------------------------------------------------------
# trend_breakout_v1
# ---------------------------------------------------------------------------

def test_breakout_requires_volume_confirmation():
    """裸突破（量不够 2xVMA20）不触发——布林格教训。"""
    daily = _base_uptrend()
    last = daily[-1]
    daily[-1] = bar(last.date, last.open, last.high, last.low,
                    last.close + Decimal("1.0"), v=1_000_000)   # 突破但量平
    assert brk.scan(daily, "600176.SH") == []


def test_breakout_fires_with_volume():
    """放量突破前高触发；zone/失效价结构正确。"""
    daily = _base_uptrend()
    prev_high = max(b.high for b in daily[:-1])
    daily[-1] = bar(daily[-1].date, daily[-1].open, prev_high + Decimal("2"),
                    daily[-1].low, prev_high + Decimal("1.5"), v=5_000_000)
    sigs = brk.scan(daily, "600176.SH")
    assert len(sigs) == 1
    s = sigs[0]
    assert s.level == prev_high                        # 区间高点=前高（不含当日）
    assert s.zone_lower == prev_high                   # 回踩前高=突破有效
    assert s.zone_upper <= s.zone_lower + Decimal("0.5") * Decimal("5")  # 0.5xATR 上限
    assert s.invalidation < s.level                    # 跌回区间=假突破


def test_breakout_requires_uptrend():
    """下跌趋势中的突破不触发（趋势过滤）。"""
    daily = _base_uptrend()
    for i, b in enumerate(daily):
        c = Decimal("20") - i * Decimal("0.1")
        daily[i] = bar(b.date, c + Decimal("0.05"), c + Decimal("0.1"),
                       c - Decimal("0.1"), c)
    prev_high = max(b.high for b in daily[:-1])
    daily[-1] = bar(daily[-1].date, daily[-1].open, prev_high + Decimal("2"),
                    daily[-1].low, prev_high + Decimal("1"), v=9_000_000)
    assert brk.scan(daily, "600176.SH") == []


# ---------------------------------------------------------------------------
# pullback_reversion_v1
# ---------------------------------------------------------------------------

def _pullback_series():
    """60 日上升趋势后回撤触及 MA20、缩量阳线企稳（缠论二买形态）。"""
    daily = _base_uptrend(60, start=10.0, step=0.15)
    # 最后一日：从高点回撤 >5%、low 触 MA20、阳线、缩量
    hi = max(b.close for b in daily)
    c = hi * Decimal("0.93")
    ma20 = sum(b.close for b in daily[-20:]) / Decimal(20)
    low = ma20 * Decimal("0.995")                    # 触及 MA20 带内
    daily[-1] = bar(daily[-1].date, c - Decimal("0.3"), c + Decimal("0.5"),
                    low, c, v=400_000)             # close>open 阳线 + 缩量
    return daily


def test_pullback_fires_on_stabilization():
    daily = _pullback_series()
    sigs = plb.scan(daily, "600176.SH")
    assert len(sigs) == 1
    s = sigs[0]
    assert s.trigger_date == daily[-1].date
    assert s.zone_lower < s.zone_upper
    assert s.invalidation < min(b.low for b in daily[-20:])


def test_pullback_no_stabilization_no_signal():
    """超跌只是状态（§9.3）：回撤到位但放量阴线 → 不触发。"""
    daily = _pullback_series()
    last = daily[-1]
    daily[-1] = bar(last.date, last.open + Decimal("0.5"), last.high,
                    last.low, last.close - Decimal("0.8"), v=5_000_000)
    assert plb.scan(daily, "600176.SH") == []


def test_pullback_requires_downtrend_free_trend():
    """无中期趋势（close < MA50）→ setup 不成立。"""
    daily = _base_uptrend(60, start=10.0, step=0.15)
    c = Decimal("5")                                   # 远低于 MA50
    daily[-1] = bar(daily[-1].date, c, c + Decimal("0.2"), c - Decimal("0.2"),
                    c + Decimal("0.1"), v=400_000)
    assert plb.scan(daily, "600176.SH") == []


# ---------------------------------------------------------------------------
# support_break_exit_v1（TECH-014 两版本）
# ---------------------------------------------------------------------------

def test_support_exit_close_version():
    """收盘跌破支撑区下沿 → 收盘后信号，下一交易日执行（版本隔离）。"""
    daily = _base_uptrend(40)
    anchor = Decimal("12.0")
    for i, b in enumerate(daily):
        c = Decimal("12.5") + (i % 3) * Decimal("0.05")
        daily[i] = bar(b.date, c, c + Decimal("0.1"), c - Decimal("0.1"), c)
    daily[-1] = bar(daily[-1].date, Decimal("11.2"), Decimal("11.3"),
                    Decimal("11.0"), Decimal("11.1"))
    sig = sbe.check_daily_break(daily, anchor, "600176.SH")
    assert sig is not None and sig.version == "close"
    assert sig.signal_ts.endswith("15:00:00+08:00")    # 收盘后可见
    assert sig.break_price < sig.zone_lower


def test_support_exit_close_version_intact():
    """未跌破支撑区 → 无信号。"""
    daily = _base_uptrend(40)
    anchor = Decimal("8.0")                            # 支撑区远在下方
    assert sbe.check_daily_break(daily, anchor, "600176.SH") is None


def test_support_exit_intraday_version_final_bar_only():
    """intraday 版本只用已完成 bar：进行中 bar 跌破不产生信号（ORCH-001）。"""
    p = sbe.SupportExitParams(version="intraday")
    anchor, atr = Decimal("12.0"), Decimal("0.5")
    bars = [("2026-12-04T10:00:00+08:00", Decimal("11.9"), False),  # 进行中，忽略
            ("2026-12-04T10:01:00+08:00", Decimal("11.95"), True)]   # 已完成，未破
    assert sbe.check_intraday_break(bars, anchor, atr, "600176.SH", p) is None
    bars2 = [("2026-12-04T10:01:00+08:00", Decimal("11.70"), True)]
    sig = sbe.check_intraday_break(bars2, anchor, atr, "600176.SH", p)
    assert sig is not None and sig.version == "intraday"
    assert sig.signal_ts == "2026-12-04T10:01:00+08:00"


def test_support_exit_version_isolation():
    """两版本参数独立：close 版不能跑 intraday 检查，反之亦然。"""
    p_close = sbe.SupportExitParams(version="close")
    p_intra = sbe.SupportExitParams(version="intraday")
    import pytest
    with pytest.raises(ValueError):
        sbe.check_intraday_break([], Decimal("1"), Decimal("1"), "X.SH", p_close)
    with pytest.raises(ValueError):
        sbe.check_daily_break([], Decimal("1"), "X.SH", p_intra)
