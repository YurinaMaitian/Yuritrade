"""big_yang_hold_v1：大阳不破 Playbook（规格 v4 §8.6.2，确定性代码）。

纪律（v4 指令 #12）：形态识别/锚点/入场区/失效价全由代码计算，
LLM 不看图说话。开发种子参数可配置，实验内冻结。

默认规则：
- t0 大阳线：实体涨幅 ≥5%、收盘位于振幅 80% 以上、量 ≥1.5×VMA20；
  high==low（一字板）排除（TECH-017）
- 低点锚定（默认）：t1~t3 三个完整交易日最低价均不低于 t0.low 才确认
  （TECH-010：只有两个交易日不得提前确认）
- 信号最早 t3 收盘后可见，t4 下一可交易时点执行（PT-001 语义）
- 确认前任何一天 low < t0.low → setup 作废
- 其他锚点（开盘/实体中点/全振幅中点）必须另建版本（TECH-011）
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional


def _d(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))


@dataclass(frozen=True)
class BigYangParams:
    body_return_min: Decimal = Decimal("0.05")      # close/open - 1
    close_position_min: Decimal = Decimal("0.80")   # (close-low)/(high-low)
    volume_vma20_min: Decimal = Decimal("1.50")
    anchor: str = "low"                              # 默认低点；其余值须另建版本
    confirmation_sessions: int = 3
    chase_max_pct: Decimal = Decimal("0.005")        # 入场区上沿 = anchor*(1+chase)

    def config_hash(self) -> str:
        raw = json.dumps(self.__dict__, default=str, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


@dataclass
class DailyBar:
    date: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int


@dataclass
class BigYangSignal:
    symbol: str
    t0_date: str
    confirm_date: str          # 第 3 个交易日收盘
    anchor_price: Decimal
    zone_lower: Decimal
    zone_upper: Decimal
    invalidation: Decimal      # = t0.low（跌破即失效）
    config_hash: str
    feature_hash: str


def _vma20(volumes: list[int], idx: int) -> Optional[Decimal]:
    """idx 当日之前的 20 日均量（不含当日；当日数据当时不可用）。"""
    if idx < 20:
        return None
    window = volumes[idx - 20:idx]
    if not window:
        return None
    return Decimal(sum(window)) / Decimal(20)


def is_big_yang(bar: DailyBar, vma20_prev: Optional[Decimal],
                p: BigYangParams) -> bool:
    """t0 判定。high==low 排除；VMA20 样本不足返回 False（不猜）。"""
    if bar.high <= bar.low:
        return False                       # TECH-017：一字板无法定义收盘位置
    if bar.open <= 0:
        return False
    body = bar.close / bar.open - Decimal(1)
    if body < p.body_return_min:
        return False
    pos = (bar.close - bar.low) / (bar.high - bar.low)
    if pos < p.close_position_min:
        return False
    if vma20_prev is None or vma20_prev <= 0:
        return False                       # 样本不足不交易
    return Decimal(bar.volume) >= p.volume_vma20_min * vma20_prev


def scan(daily: list[DailyBar], symbol: str,
         p: BigYangParams = BigYangParams()) -> list[BigYangSignal]:
    """纯函数扫描：给定日线序列（按日期升序，全部当时已完成），
    返回所有已确认信号。无前视：确认只用 t0 之后第 1~3 根 bar。"""
    if p.anchor not in ("low",):
        raise ValueError(f"锚点 {p.anchor} 必须另建策略版本（TECH-011）")
    volumes = [b.volume for b in daily]
    signals: list[BigYangSignal] = []
    i = 0
    while i < len(daily):
        bar = daily[i]
        if not is_big_yang(bar, _vma20(volumes, i), p):
            i += 1
            continue
        # 确认窗口：t1 ~ t(confirmation_sessions)
        need = p.confirmation_sessions
        if i + need >= len(daily) + 1 or i + need > len(daily) - 1 + 1:
            pass
        confirm_idx = i + need              # t3 收盘
        if confirm_idx > len(daily) - 1:
            break                           # 数据不足，不猜（回放末尾正常）
        anchor = {"low": bar.low}.get(p.anchor)
        if anchor is None:
            raise ValueError(f"锚点 {p.anchor} 必须另建策略版本（TECH-011）")
        ok = True
        for j in range(i + 1, confirm_idx + 1):
            if daily[j].low < anchor:       # 跌破锚点 → setup 作废
                ok = False
                break
        if ok:
            feat = json.dumps(
                [{"d": b.date, "o": str(b.open), "h": str(b.high),
                  "l": str(b.low), "c": str(b.close), "v": b.volume}
                 for b in daily[i:confirm_idx + 1]],
                sort_keys=True)
            signals.append(BigYangSignal(
                symbol=symbol, t0_date=bar.date,
                confirm_date=daily[confirm_idx].date,
                anchor_price=anchor,
                zone_lower=anchor,
                zone_upper=anchor * (Decimal(1) + p.chase_max_pct),
                invalidation=bar.low,
                config_hash=p.config_hash(),
                feature_hash=hashlib.sha256(feat.encode()).hexdigest()[:16]))
            i = confirm_idx + 1             # 同一事件只开一次新仓
        else:
            i += 1
    return signals
