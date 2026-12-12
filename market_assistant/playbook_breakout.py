"""trend_breakout_v1：趋势突破 Playbook（规格 v4 §8.4，确定性代码）。

开发种子（可配置，实验内冻结）：
- setup：上升趋势过滤——close > MA20 且 MA20 >= MA20[5]（震荡市假突破太多，
  裸突破不做；布林带教训：触碰通道本身不是信号，突破才是）
- 区间高点：前 lookback=20 个已完成交易日最高价（不含当日）
- trigger：当日收盘 > 区间高点 且 当日量 >= 2.0 x VMA20（放量确认，
  吸收"缺口/平台放量突破"经验；一字板 high==low 排除）
- entry：zone = [区间高点, min(close, 区间高点 + 0.5xATR14)]（突破回踩有效）
- invalidation = 区间高点 - 0.5xATR14（跌回区间 = 假突破）
- 信号当日收盘后可见，下一可交易时点执行（PT-001 / TECH-002）
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from .playbook_bigyang import DailyBar


@dataclass(frozen=True)
class BreakoutParams:
    ma_period: int = 20
    ma_slope_sessions: int = 5
    lookback: int = 20               # 前序区间高点窗口（不含当日）
    volume_confirm_multiple: Decimal = Decimal("2.0")
    atr_period: int = 14
    chase_atr: Decimal = Decimal("0.5")     # max_chase_distance_atr 种子
    invalidation_atr: Decimal = Decimal("0.5")

    def config_hash(self) -> str:
        raw = json.dumps(self.__dict__, default=str, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


@dataclass
class BreakoutSignal:
    symbol: str
    breakout_date: str
    level: Decimal                  # 区间高点（前高）
    zone_lower: Decimal
    zone_upper: Decimal
    invalidation: Decimal
    config_hash: str
    feature_hash: str


def _ma(closes: list[Decimal], idx: int, period: int) -> Optional[Decimal]:
    """closes[idx-period+1 .. idx] 均值（含 idx，全部当时已完成）。"""
    if idx + 1 < period:
        return None
    return sum(closes[idx - period + 1:idx + 1]) / Decimal(period)


def _atr14(bars: list[DailyBar], idx: int, period: int = 14) -> Optional[Decimal]:
    """Wilder ATR（从 idx-period 开始需要前收盘；样本不足返回 None 不猜）。"""
    if idx < period:
        return None
    trs: list[Decimal] = []
    for j in range(idx - period + 1, idx + 1):
        prev_close = bars[j - 1].close
        tr = max(bars[j].high - bars[j].low,
                 abs(bars[j].high - prev_close),
                 abs(bars[j].low - prev_close))
        trs.append(tr)
    return sum(trs) / Decimal(period)


def _vma20(volumes: list[int], idx: int) -> Optional[Decimal]:
    if idx < 20:
        return None
    return Decimal(sum(volumes[idx - 20:idx])) / Decimal(20)


def scan(daily: list[DailyBar], symbol: str,
         p: BreakoutParams = BreakoutParams()) -> list[BreakoutSignal]:
    """纯函数扫描，无前视：区间高点不含当日，VMA20 不含当日。"""
    closes = [b.close for b in daily]
    volumes = [b.volume for b in daily]
    signals: list[BreakoutSignal] = []
    for i in range(len(daily)):
        bar = daily[i]
        if bar.high <= bar.low:
            continue                            # 一字板排除
        ma = _ma(closes, i, p.ma_period)
        if ma is None:
            continue
        slope_ref = i - p.ma_slope_sessions
        if slope_ref < 0:
            continue
        ma_ref = _ma(closes, slope_ref, p.ma_period)
        if ma_ref is None:
            continue
        if not (bar.close > ma and ma >= ma_ref):   # setup：趋势过滤
            continue
        lo = max(0, i - p.lookback)
        level = max(b.high for b in daily[lo:i])    # 前序区间高点（不含当日）
        if bar.close <= level:                      # trigger 未成立
            continue
        vma = _vma20(volumes, i)
        if vma is None or vma <= 0:
            continue
        if Decimal(bar.volume) < p.volume_confirm_multiple * vma:  # 放量确认
            continue
        atr = _atr14(daily, i, p.atr_period)
        if atr is None:
            continue
        upper_cap = level + p.chase_atr * atr
        feat = json.dumps(
            [{"d": b.date, "o": str(b.open), "h": str(b.high), "l": str(b.low),
              "c": str(b.close), "v": b.volume} for b in daily[lo:i + 1]],
            sort_keys=True)
        signals.append(BreakoutSignal(
            symbol=symbol, breakout_date=bar.date, level=level,
            zone_lower=level,
            zone_upper=min(bar.close, upper_cap),
            invalidation=level - p.invalidation_atr * atr,
            config_hash=p.config_hash(),
            feature_hash=hashlib.sha256(feat.encode()).hexdigest()[:16]))
    return signals
