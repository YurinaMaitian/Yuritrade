"""日线特征：均线/区间位置/量比（v4 §8.4 因子目录的最小集）。

纯函数计算，供 Playbook/LLM 上下文/前端展示共用。"""

from __future__ import annotations

from decimal import Decimal
from typing import Optional


def _d(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))


def ma(closes: list[Decimal], n: int, idx: Optional[int] = None) -> Optional[Decimal]:
    """idx 日（含）的 n 日均线；样本不足返回 None（不猜）。"""
    idx = len(closes) - 1 if idx is None else idx
    if idx + 1 < n:
        return None
    window = closes[idx - n + 1: idx + 1]
    return sum((_d(c) for c in window), Decimal("0")) / Decimal(n)


def range_position(closes: list[Decimal], lookback: int = 60,
                   idx: Optional[int] = None) -> Optional[Decimal]:
    """当前收盘在 lookback 日 [最低, 最高] 区间中的位置 0~1；样本不足返回 None。"""
    idx = len(closes) - 1 if idx is None else idx
    if idx + 1 < max(lookback, 2):
        return None
    window = [_d(c) for c in closes[idx - lookback + 1: idx + 1]]
    lo, hi = min(window), max(window)
    if hi <= lo:
        return None
    return (_d(closes[idx]) - lo) / (hi - lo)


def rvol(volumes: list[int], n: int = 20, idx: Optional[int] = None) -> Optional[Decimal]:
    """当日量 / 前 n 日均量（不含当日）；样本不足返回 None。"""
    idx = len(volumes) - 1 if idx is None else idx
    if idx < n:
        return None
    base = sum(volumes[idx - n: idx]) / n
    if base <= 0:
        return None
    return Decimal(volumes[idx]) / Decimal(base)


def market_context(closes: list[Decimal], volumes: list[int],
                   day: str) -> dict:
    """LLM 与 Playbook 共用的"位置感"摘要。未知字段恒为 None（不编造）。"""
    if not closes:
        return {"day": day}
    last = _d(closes[-1])
    ma5, ma20, ma250 = ma(closes, 5), ma(closes, 20), ma(closes, 250)
    pos = range_position(closes, 60)
    vol_ratio = rvol(volumes, 20)
    return {
        "day": day, "close": str(last),
        "ma5": str(ma5) if ma5 else None,
        "ma20": str(ma20) if ma20 else None,
        "ma250": str(ma250) if ma250 else None,
        "vs_ma20": ("above" if ma20 and last > ma20 else
                    "below" if ma20 and last < ma20 else None),
        "range_pos_60d": str(pos.quantize(Decimal("0.01"))) if pos is not None else None,
        "rvol20": str(vol_ratio.quantize(Decimal("0.01"))) if vol_ratio is not None else None,
    }
