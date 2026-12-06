"""support_break_exit_v1：支撑失效退出（规格 v4 §8.6.5，确定性代码）。

与缠论"跌破中枢下沿 ZD"同构；§8.6.5 纪律全部落实：
- 支撑区 = 持仓批次锚点价 ± support_zone_atr x ATR14（默认 0.5，开发种子）
- 两个版本，参数独立、不得混用（TECH-014）：
  * close_break：日线收盘 < 支撑区下沿 → 收盘后可见，下一交易日执行
  * intraday_break：任一已完成分钟 bar 的 low < 下沿 → 下一有效行情执行；
    盘中版本必须用已完成 bar（进行中的 bar 不算，ORCH-001）
- 支撑价不是保证成交价：跌停/停牌/流动性不足/T+1 由撮合层处理，
  本模块只产出退出信号，不承诺按支撑价成交
- 风险退出优先于新开买入；本策略只减仓/退出，不制造多头逻辑（TECH-009）
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional


@dataclass(frozen=True)
class SupportExitParams:
    version: str = "close"                    # close | intraday（TECH-014 分版本）
    support_zone_atr: Decimal = Decimal("0.5")
    atr_period: int = 14

    def __post_init__(self):
        if self.version not in ("close", "intraday"):
            raise ValueError(f"version 必须是 close|intraday: {self.version}")

    def config_hash(self) -> str:
        raw = json.dumps(self.__dict__, default=str, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


@dataclass
class SupportBreakSignal:
    symbol: str
    version: str
    anchor: Decimal                # 持仓批次锚点价
    zone_lower: Decimal            # 支撑区下沿
    break_price: Decimal           # 触发判定的价格（收盘或盘中 low）
    signal_ts: str                 # 信号可见时间（收盘日 / 跌破 bar 时间）
    config_hash: str
    feature_hash: str


def _wilder_atr14(highs, lows, closes, idx, period=14) -> Optional[Decimal]:
    if idx < period:
        return None
    trs = []
    for j in range(idx - period + 1, idx + 1):
        prev = closes[j - 1]
        trs.append(max(highs[j] - lows[j],
                       abs(highs[j] - prev), abs(lows[j] - prev)))
    return sum(trs) / Decimal(period)


def support_zone(anchor: Decimal, atr: Decimal,
                 p: SupportExitParams) -> tuple[Decimal, Decimal]:
    """支撑区 = anchor ± 0.5 x ATR14（§8.6.3 同款定义）。"""
    half = p.support_zone_atr * atr
    return anchor - half, anchor + half


def check_daily_break(daily, anchor: Decimal, symbol: str,
                      p: SupportExitParams = SupportExitParams(),
                      conn=None) -> Optional[SupportBreakSignal]:
    """close_break 版本：日线收盘跌破支撑区下沿。"""
    if p.version != "close":
        raise ValueError("check_daily_break 只服务 close 版本")
    highs = [b.high for b in daily]
    lows = [b.low for b in daily]
    closes = [b.close for b in daily]
    for i in range(len(daily)):
        atr = _wilder_atr14(highs, lows, closes, i, p.atr_period)
        if atr is None:
            continue
        zl, _ = support_zone(anchor, atr, p)
        if closes[i] < zl:
            _maybe_notify_break(conn, symbol, anchor, zl, closes[i],
                                f"{daily[i].date}T15:00:00+08:00", "close")
            feat = json.dumps({"anchor": str(anchor), "zl": str(zl),
                               "close": str(closes[i]), "i": i}, sort_keys=True)
            return SupportBreakSignal(
                symbol=symbol, version=p.version, anchor=anchor,
                zone_lower=zl, break_price=closes[i],
                signal_ts=f"{daily[i].date}T15:00:00+08:00",
                config_hash=p.config_hash(),
                feature_hash=hashlib.sha256(feat.encode()).hexdigest()[:16])
    return None


def check_intraday_break(minute_bars: list[tuple[str, Decimal, Decimal]],   # (ts, low, is_final)
                         anchor: Decimal, atr: Decimal, symbol: str,
                         p: SupportExitParams = SupportExitParams("intraday"),
                         conn=None) -> Optional[SupportBreakSignal]:
    """intraday_break 版本：已完成分钟 bar 跌破支撑区下沿。

    minute_bars 必须只含 is_final=True 的 bar（ORCH-001）；进行中的 bar
    由调用方过滤，混入是调用方违规。
    """
    if p.version != "intraday":
        raise ValueError("check_intraday_break 只服务 intraday 版本")
    zl, _ = support_zone(anchor, atr, p)
    for ts, low, is_final in minute_bars:
        if not is_final:
            continue                        # 防御：进行中 bar 直接跳过
        if low < zl:
            _maybe_notify_break(conn, symbol, anchor, zl, low, ts, "intraday")
            feat = json.dumps({"anchor": str(anchor), "zl": str(zl),
                               "low": str(low), "ts": ts}, sort_keys=True)
            return SupportBreakSignal(
                symbol=symbol, version=p.version, anchor=anchor,
                zone_lower=zl, break_price=low, signal_ts=ts,
                config_hash=p.config_hash(),
                feature_hash=hashlib.sha256(feat.encode()).hexdigest()[:16])
    return None


def _maybe_notify_break(conn, symbol, anchor, zl, break_price, ts, version) -> None:
    """§14.1 P0：支撑跌破（风险事件）立即推送；失败不阻断退出信号。"""
    if conn is None:
        return
    try:
        from .notifications.outbox import enqueue
        enqueue(conn, "qq", f"🚨 支撑跌破：{symbol}",
                f"{version} 版支撑失效：锚点 {anchor}，支撑区下沿 {zl}，"
                f"触发价 {break_price}（{ts}）。风险退出优先，"
                f"下一可交易时点执行，成交价不保证。",
                dedup_key=f"sbreak:{symbol}:{version}:{str(break_price)}",
                priority="p0")
    except Exception:
        pass
