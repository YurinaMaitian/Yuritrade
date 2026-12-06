"""§8.2 量比三件套验收：同时段口径（VOL-001~003）、robust_z 不伪造异常。"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.market_assistant import volume_anomaly as va


# ---------------------------------------------------------------------------
# VOL-001：跨时段直接比较被禁止（同时段口径）
# ---------------------------------------------------------------------------

def test_vol001_same_bucket_only():
    """开盘时段的量只与历史开盘时段比；午间历史不进入分母。"""
    hist_open = [100] * 20                     # 历史 20 日同时段（开盘桶）
    hist_midday = [5000] * 20                  # 午间桶量再大也不混入
    today_open = 300
    r = va.rvol_bar(today_open, hist_open)
    assert r is not None and abs(r - Decimal("3")) < Decimal("0.01")
    # 用午间历史算开盘量比 -> 完全不同的值，证明口径隔离
    r_mid = va.rvol_bar(today_open, hist_midday)
    assert abs(r_mid - Decimal("0.06")) < Decimal("0.01")


def test_rvol_bar_sample_insufficient():
    """历史有效交易日不足 N=20 -> 样本不足返回空，不猜。"""
    assert va.rvol_bar(300, [100] * 19) is None
    assert va.rvol_bar(300, [100] * 20) is not None


def test_bucket_of_separates_sessions():
    """VOL-003 分桶：集合竞价/首5分钟/连续/午间/尾盘各自成桶。"""
    assert va.intraday_bucket("2026-12-04T09:25:00+08:00") == "auction"
    assert va.intraday_bucket("2026-12-04T09:31:00+08:00") == "open_5m"
    assert va.intraday_bucket("2026-12-04T10:00:00+08:00") == "am_continuous"
    assert va.intraday_bucket("2026-12-04T11:59:00+08:00") == "midday"
    assert va.intraday_bucket("2026-12-04T13:00:00+08:00") == "midday"
    assert va.intraday_bucket("2026-12-04T14:00:00+08:00") == "pm_continuous"
    assert va.intraday_bucket("2026-12-04T14:59:00+08:00") == "close_30m"
    assert len(va.BUCKETS) == 6


# ---------------------------------------------------------------------------
# VOL-002：盘中累计只能用 t 之前的数据
# ---------------------------------------------------------------------------

def test_vol002_cum_uses_truncated_series():
    """10:00 的累计量比只用 10:00 之前的 bar；之后的 bar 不得渗入。"""
    bars = [(f"2026-12-04T{hm}:00+08:00", v) for hm, v in
            [("09:31", 100), ("09:32", 100), ("10:00", 100),
             ("10:01", 99999), ("14:59", 99999)]]
    cum10 = va.cum_volume_to(bars, "2026-12-04T10:00:00+08:00")
    assert cum10 == 300                          # 10:01 与 14:59 被截断
    hist = [300] * 20
    r = va.rvol_cum(cum10, hist)
    assert r == Decimal("1")
    # 若误用完整日数据，累计会爆大 -> 比值远偏离 1（本测试证明截断生效）


def test_cum_volume_to_sorts_and_rejects_negative():
    bars = [("2026-12-04T10:00:00+08:00", 50), ("2026-12-04T09:31:00+08:00", 50)]
    assert va.cum_volume_to(bars, "2026-12-04T10:00:00+08:00") == 100
    with pytest.raises(va.VolumeAnomalyError):
        va.cum_volume_to([("2026-12-04T09:31:00+08:00", -1)], "2026-12-04T10:00:00+08:00")


def test_build_bucket_history_never_mixes_buckets():
    """VOL-003：build_bucket_history 只提取指定桶，别的桶的量大也不混入。"""
    day = [("2026-12-04T09:25:00+08:00", 1000),   # auction 巨量
           ("2026-12-04T09:31:00+08:00", 100),
           ("2026-12-04T09:32:00+08:00", 100)]
    days = {f"2026-11-{i:02d}": day for i in range(1, 21)}
    hist = va.build_bucket_history(days, "open_5m")
    assert hist == [200] * 20                    # auction 的 1000 不在其中
    hist_a = va.build_bucket_history(days, "auction")
    assert hist_a == [1000] * 20


# ---------------------------------------------------------------------------
# robust_z：MAD=0 / 样本不足 -> 空 + 原因，绝不输出无穷大
# ---------------------------------------------------------------------------

def test_robust_z_hand_computed():
    import math
    base = [80, 90, 100, 110, 120, 85, 95, 105, 115, 125]  # 10 个样本，MAD>0
    z, reason = va.robust_z([math.log1p(v) for v in base])
    assert z is not None and reason is None
    assert abs(z - Decimal("1.0948")) < Decimal("0.001")   # 手算验证


def test_robust_z_mad_zero_returns_none_with_reason():
    import math
    vals = [math.log1p(100)] * 12                 # 全部等量 -> MAD=0
    z, reason = va.robust_z(vals)
    assert z is None and "MAD=0" in reason        # 不输出无穷大


def test_robust_z_insufficient_samples():
    import math
    z, reason = va.robust_z([math.log1p(100)] * 5)
    assert z is None and "样本不足" in reason


# ---------------------------------------------------------------------------
# 换手率：无可靠流通股本 -> 空
# ---------------------------------------------------------------------------

def test_turnover_none_without_float_shares():
    assert va.turnover_rate(1_000_000, None) is None
    assert va.turnover_rate(1_000_000, 0) is None
    t = va.turnover_rate(1_000_000, 100_000_000)
    assert t is not None and abs(t - Decimal("0.01")) < Decimal("0.0001")


# ---------------------------------------------------------------------------
# 负量显式拒绝
# ---------------------------------------------------------------------------

def test_negative_volume_rejected():
    with pytest.raises(va.VolumeAnomalyError):
        va.rvol_bar(-5, [100] * 20)
    with pytest.raises(va.VolumeAnomalyError):
        va.rvol_cum(-5, [100] * 20)
