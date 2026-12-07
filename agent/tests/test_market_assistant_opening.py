"""opening_behavior_v1：缺口+放量+检查点三重门，反向只观察。"""

from __future__ import annotations

from decimal import Decimal as D

from src.market_assistant.playbook_opening import (
    OpeningParams, scan)


def _bars():
    """09:31-09:35 五根开盘桶 bar（已完成），09:36 起连续竞价。"""
    bars = []
    for i, mm in enumerate(range(31, 36)):
        bars.append((f"2026-12-07T09:{mm:02d}:00+08:00", D("500000")))
    bars.append(("2026-12-07T09:45:00+08:00", D("300000")))
    return bars


HIST = [D("200000")] * 20          # 历史开盘桶量：今日 250 万 → rvol=12.5


def test_gap_up_with_volume_fires():
    """放量高开 + 过检查点 → direction=1，zone/失效价结构正确。"""
    sig = scan(prev_close=D("10.0"), today_open=D("10.2"),   # +2% 缺口
               minute_bars=_bars(), history_open_volumes=HIST,
               today_high=D("10.5"), atr=D("0.2"),
               symbol="600176.SH", ts="2026-12-07T09:46:00+08:00")
    assert sig is not None and sig.direction == 1
    assert sig.opening_rvol >= D("2")
    assert sig.zone_lower >= D("10.2")            # 不低于开盘
    assert sig.invalidation == D("10.2")          # 跌回开盘=失效


def test_no_volume_no_fire():
    """裸缺口不追（VOL 纪律：无量比不触发）。"""
    sig = scan(prev_close=D("10.0"), today_open=D("10.2"),
               minute_bars=_bars(), history_open_volumes=[D("3000000")] * 20,   # rvol=0.83 < 2 无量
               today_high=D("10.5"), atr=D("0.2"),
               symbol="600176.SH", ts="2026-12-07T09:46:00+08:00")
    assert sig is None


def test_gap_down_observation_only():
    """缺口向下 → direction=0 观察信号，无 zone（不生成买单）。"""
    sig = scan(prev_close=D("10.0"), today_open=D("9.8"),
               minute_bars=_bars(), history_open_volumes=HIST,
               today_high=D("10.0"), atr=D("0.2"),
               symbol="600176.SH", ts="2026-12-07T09:46:00+08:00")
    assert sig is not None and sig.direction == 0
    assert sig.zone_lower == 0 and sig.zone_upper == 0


def test_before_checkpoint_no_fire():
    """未到 09:45 检查点不判定。"""
    sig = scan(prev_close=D("10.0"), today_open=D("10.2"),
               minute_bars=_bars(), history_open_volumes=HIST,
               today_high=D("10.5"), atr=D("0.2"),
               symbol="600176.SH", ts="2026-12-07T09:40:00+08:00")
    assert sig is None


def test_small_gap_no_fire():
    """缺口 <1.5% 不触发（噪音过滤）。"""
    sig = scan(prev_close=D("10.0"), today_open=D("10.05"),
               minute_bars=_bars(), history_open_volumes=HIST,
               today_high=D("10.5"), atr=D("0.2"),
               symbol="600176.SH", ts="2026-12-07T09:46:00+08:00")
    assert sig is None
