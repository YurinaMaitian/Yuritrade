"""缠论 levels 确定性计算模块（投顾三层融合 v0.2 §8，§8.9 第 2 级 shadow）。

从 K 线序列确定性计算 中枢 ZG/ZD（LLM 只给级别标签，数字全出自这里）：
包含处理 → 分型 → 笔（62课口径：分型间 ≥4 根独立K线）→ 中枢
（连续三笔重叠区间）。

诚实边界（相对 chan.py / czsc 全量实现）：
- 只算"连续三笔重叠"这一核心定义，不做线段/走势类型递归
- 手工 fixture 是唯一验收依据（§22 评审遗留小修①）；合成数据只做压力
- config_hash 含笔口径/合并规则/ATR周期/级别/窗口，版本化可回放

窗口按级别日历换算（评审遗留小修②），ATR 周期钉进 config（小修④）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

LEVEL_LOOKBACK_DAYS = {"30分": 90, "日线": 730, "周线": 1825}   # 日历时间
ATR_PERIOD = 14                                                  # 钉死进 config_hash


@dataclass(frozen=True)
class ChanConfig:
    pen_rule: str = "62课gap>=4"
    merge_rule: str = "directional"
    atr_period: int = ATR_PERIOD
    level: str = "日线"
    version: str = "cfg:chan:v1"

    def config_hash(self) -> str:
        raw = json.dumps(self.__dict__, sort_keys=True)
        return "cfg:" + hashlib.sha256(raw.encode()).hexdigest()[:12]


class LevelsError(ValueError):
    pass


def merge_included(highs: list[Decimal], lows: list[Decimal]) -> list[tuple[int, Decimal, Decimal]]:
    """包含处理：上涨取高高、下跌取低低，返回 [(idx, high, low)]。"""
    out: list[tuple[int, Decimal, Decimal]] = []
    direction = 0
    for i, (h, l) in enumerate(zip(highs, lows)):
        if out:
            _, ph, pl = out[-1]
            included = (h <= ph and l >= pl) or (h >= ph and l <= pl)
            if included:
                _, oh, ol = out[-1]
                oi = out[-1][0]
                if direction >= 0:
                    out[-1] = (oi, max(oh, h), max(ol, l))
                else:
                    out[-1] = (oi, min(oh, h), min(ol, l))
                continue
            direction = 1 if h > ph else -1
        out.append((i, h, l))
    return out


def find_fractals(merged: list[tuple[int, Decimal, Decimal]]) -> list[tuple[str, int, Decimal]]:
    """顶/底分型：中间K线高/低点为三K最高/最低。返回 [(顶|底, idx, price)]。"""
    out = []
    for j in range(1, len(merged) - 1):
        _, ph, pl = merged[j - 1]
        _, h, l = merged[j]
        _, nh, nl = merged[j + 1]
        if h > ph and h > nh:
            out.append(("顶", merged[j][0], h))
        elif l < pl and l < nl:
            out.append(("底", merged[j][0], l))
    return out


def build_bi(fractals: list[tuple[str, int, Decimal]], gap: int = 4) -> list[tuple[str, int, Decimal]]:
    """62课口径成笔：相邻异名分型且原始K线索引差 > gap。"""
    bi = []
    for f in fractals:
        if not bi:
            bi.append(f)
            continue
        if f[0] != bi[-1][0] and f[1] - bi[-1][1] > gap:
            bi.append(f)
        elif f[0] == bi[-1][0] and (
                (f[0] == "顶" and f[2] > bi[-1][2]) or
                (f[0] == "底" and f[2] < bi[-1][2])):
            bi[-1] = f
    return bi


def find_zhongshu(bi: list[tuple[str, int, Decimal]], need: int = 3):
    """连续 need 笔（need+1 个端点）的重叠区间 → (ZG, ZD)；不足返回 None。

    每段笔 = [min(端点), max(端点)]；ZG = 各段高点最小值，
    ZD = 各段低点最大值；ZG > ZD 才有重叠（中枢）。"""
    if len(bi) < need + 1:
        return None
    for i in range(len(bi) - need):
        seg = bi[i:i + need + 1]
        highs_ = [max(seg[j][2], seg[j + 1][2]) for j in range(need)]
        lows_ = [min(seg[j][2], seg[j + 1][2]) for j in range(need)]
        zg, zd = min(highs_), max(lows_)
        if zg > zd:
            return (zg, zd)
    return None


def compute_levels(highs, lows, cfg: ChanConfig = ChanConfig()):
    """主入口：K线 → 中枢 (ZG, ZD)。highs/lows 为 Decimal 序列。"""
    if len(highs) < 30:
        raise LevelsError("样本不足（至少 30 根K线才能含处理+分型+三笔）")
    merged = merge_included(highs, lows)
    fractals = find_fractals(merged)
    bi = build_bi(fractals)
    zh = find_zhongshu(bi)
    return {
        "ZG": str(zh[0]) if zh else None,
        "ZD": str(zh[1]) if zh else None,
        "bi_count": len(bi),
        "config_hash": cfg.config_hash(),
        "levels_source": "deterministic",
    }


def lookback_days(level: str) -> int:
    if level not in LEVEL_LOOKBACK_DAYS:
        raise LevelsError(f"level ∈ {tuple(LEVEL_LOOKBACK_DAYS)}")
    return LEVEL_LOOKBACK_DAYS[level]
