"""pullback_reversion_v1：回撤与均值回归 Playbook（规格 v4 §8.4/§9.3）。

与缠论"第二类买点"同构：中期趋势中的一段回调，不创新低后缩量企稳。
开发种子（可配置，实验内冻结）：
- setup：中期趋势向上——close > MA50（样本不足不成立，不猜）
- 回撤：近 lookback=20 日最高 close 回撤 >= pullback_min=5%，
  且当日 low 触及 MA20（|low - MA20| / MA20 <= touch_band=2%）
- 企稳（trigger，缺一不可，§9.3：超跌只是状态，必须等冻结的企稳条件）：
  1) 当日阳线 close > open（止跌 K 线）
  2) 缩量：当日量 <= shrink_factor=0.8 x VMA20（动量背驰的量能表达，
     缠论"背驰"同构——卖压衰竭）
- entry zone = [close*(1-chase), close*(1+chase)]；chase=0.5%
- invalidation = 回撤段最低 low - 0.5xATR14（跌破回撤低点 = 结构破坏）
- 信号当日收盘后可见，下一可交易时点执行；基本面利空否决若启用则归
  混合策略（TECH-007），本模块保持纯技术。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from .playbook_bigyang import DailyBar
from .playbook_breakout import _atr14, _ma, _vma20


@dataclass(frozen=True)
class PullbackParams:
    trend_ma_period: int = 50
    lookback: int = 20
    pullback_min: Decimal = Decimal("0.05")
    touch_band: Decimal = Decimal("0.02")       # low 触及 MA20 的带宽
    shrink_factor: Decimal = Decimal("0.8")     # 缩量阈值（背驰）
    chase_pct: Decimal = Decimal("0.005")
    invalidation_atr: Decimal = Decimal("0.5")
    atr_period: int = 14

    def config_hash(self) -> str:
        raw = json.dumps(self.__dict__, default=str, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


@dataclass
class PullbackSignal:
    symbol: str
    trigger_date: str
    ma_touched: Decimal
    zone_lower: Decimal
    zone_upper: Decimal
    invalidation: Decimal
    config_hash: str
    feature_hash: str


def scan(daily: list[DailyBar], symbol: str,
         p: PullbackParams = PullbackParams()) -> list[PullbackSignal]:
    """纯函数扫描，无前视：MA50/MA20/VMA20 均只用当日及之前已完成 bar。"""
    closes = [b.close for b in daily]
    volumes = [b.volume for b in daily]
    signals: list[PullbackSignal] = []
    for i in range(len(daily)):
        bar = daily[i]
        if bar.high <= bar.low:
            continue                            # 一字板排除
        ma50 = _ma(closes, i, p.trend_ma_period)
        ma20 = _ma(closes, i, 20)
        if ma50 is None or ma20 is None:
            continue                            # setup 样本不足，不猜
        if not (bar.close > ma50 and bar.close > ma20):
            continue                            # setup：中期趋势向上
        lo = max(0, i - p.lookback)
        hi_close = max(closes[lo:i + 1])
        if hi_close <= 0:
            continue
        drawdown = Decimal("1") - bar.close / hi_close
        if drawdown < p.pullback_min:           # 回撤不足——正常上涨，不是回踩
            continue
        if abs(bar.low - ma20) / ma20 > p.touch_band:   # 未触及 MA20 支撑带
            continue
        if not (bar.close > bar.open):          # 企稳 1/2：止跌阳线
            continue
        vma = _vma20(volumes, i)
        if vma is None or vma <= 0:
            continue
        if Decimal(bar.volume) > p.shrink_factor * vma:  # 企稳 2/2：缩量（背驰）
            continue
        atr = _atr14(daily, i, p.atr_period)
        if atr is None:
            continue
        lo_low = min(b.low for b in daily[lo:i + 1])     # 回撤段最低 low
        feat = json.dumps(
            [{"d": b.date, "o": str(b.open), "h": str(b.high), "l": str(b.low),
              "c": str(b.close), "v": b.volume} for b in daily[lo:i + 1]],
            sort_keys=True)
        signals.append(PullbackSignal(
            symbol=symbol, trigger_date=bar.date, ma_touched=ma20,
            zone_lower=bar.close * (Decimal(1) - p.chase_pct),
            zone_upper=bar.close * (Decimal(1) + p.chase_pct),
            invalidation=lo_low - p.invalidation_atr * atr,
            config_hash=p.config_hash(),
            feature_hash=hashlib.sha256(feat.encode()).hexdigest()[:16]))
    return signals
