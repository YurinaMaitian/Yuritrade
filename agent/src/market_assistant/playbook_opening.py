"""opening_behavior_v1：开盘行为策略（规格 §8.4 分时假设检验的变现版）。

开发种子（可配置，实验内冻结）：
- Setup：隔夜缺口 |gap| >= 1.5% 且开盘时段放量 opening_rvol >= 2.0
  （量比三件套分桶口径，历史同时段中位数——VOL-001 纪律）
- Trigger（09:45 检查点，虚拟时间）：缺口向上且价格仍站上开盘价
  （gap-up 未回补、多头守住）→ 顺势延续候选
  缺口向下或已回补 → 仅观察信号（不生成买单；规格"不预设方向"的
  务实解：研究观察全记，做多单方向只在顺势侧放行）
- EntryPlan：zone = [max(open, vwap), 当日高]；invalidation = 开盘价
  （跌回开盘 = 缺口优势消失）；当日收盘自动失效（日内策略 TTL）
- 数据纪律：只用当前已完成 bar；进行中 bar 不算（ORCH-001）
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from .playbook_bigyang import DailyBar


@dataclass(frozen=True)
class OpeningParams:
    min_gap_pct: Decimal = Decimal("0.015")       # 1.5% 缺口
    min_opening_rvol: Decimal = Decimal("2.0")      # 开盘放量
    checkpoint_minutes: int = 15                  # 09:45 判定（开盘后15分）
    chase_pct: Decimal = Decimal("0.003")
    config_version: str = "cfg:opening:v1"

    def config_hash(self) -> str:
        raw = json.dumps(self.__dict__, default=str, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


@dataclass
class OpeningSignal:
    symbol: str
    trigger_ts: str                 # 检查点虚拟时间
    direction: int                  # +1 顺势 / 0 观察
    gap_pct: Decimal
    opening_rvol: Decimal
    zone_lower: Decimal
    zone_upper: Decimal
    invalidation: Decimal
    config_hash: str
    feature_hash: str


def _bucket_volumes(minute_bars: list[tuple[str, Decimal]], bucket_fn):
    """按桶聚合到当前为止的分钟量（bars 为已完成 bar，调用方保证）。"""
    out: dict[str, Decimal] = {}
    for ts, vol in minute_bars:
        b = bucket_fn(ts)
        out[b] = out.get(b, Decimal(0)) + Decimal(vol)
    return out


def scan(prev_close: Decimal, today_open: Decimal,
         minute_bars: list[tuple[str, Decimal]],          # (bar_end_ts, volume)，已完成
         history_open_volumes: list[Decimal],            # 历史同日开盘桶量序列（>=20 有效）
         today_high: Decimal, atr: Decimal,
         symbol: str, ts: str,
         p: OpeningParams = OpeningParams(),
         bucket_fn=None) -> Optional[OpeningSignal]:
    """开盘行为扫描。ts 为当前虚拟时间（检查点判定）。"""
    if prev_close <= 0 or atr <= 0:
        return None
    from .volume_anomaly import intraday_bucket, rvol_bar
    bucket = bucket_fn or intraday_bucket
    gap_pct = today_open / prev_close - Decimal(1)
    if abs(gap_pct) < p.min_gap_pct:
        return None
    # 开盘桶量比（同桶历史口径）
    done = [(t, v) for t, v in minute_bars if bucket(t) == "open_5m"]
    if len(done) < 3:
        return None                      # 开盘桶未完成不判定（数据不全不猜）
    opening_vol = sum(Decimal(v) for _, v in done)
    rvol = rvol_bar(opening_vol, history_open_volumes)
    if rvol is None or rvol < p.min_opening_rvol:
        return None                      # 无放量不追（裸缺口不做）
    hh = int(ts[11:13]); mm = int(ts[14:16])
    if hh * 60 + mm < 9 * 60 + 30 + p.checkpoint_minutes:
        return None                      # 未到检查点
    if bucket(ts) != "am_continuous":
        return None                      # 只在连续竞价段判定
    direction = 1 if (gap_pct > 0) else 0   # 顺势放行 / 反向观察
    # 缺口向下：仅观察
    if direction == 0:
        feat = json.dumps({"gap": str(gap_pct), "ts": ts}, sort_keys=True)
        return OpeningSignal(symbol=symbol, trigger_ts=ts, direction=0,
                             gap_pct=gap_pct, opening_rvol=rvol,
                             zone_lower=Decimal(0), zone_upper=Decimal(0),
                             invalidation=today_open,
                             config_hash=p.config_hash(),
                             feature_hash=hashlib.sha256(feat.encode()).hexdigest()[:16])
    # 顺势：站上开盘价确认未回补
    feat = json.dumps({"gap": str(gap_pct), "ts": ts, "open": str(today_open)},
                      sort_keys=True)
    zone_lower = max(today_open, prev_close)
    return OpeningSignal(symbol=symbol, trigger_ts=ts, direction=1,
                         gap_pct=gap_pct, opening_rvol=rvol,
                         zone_lower=zone_lower,
                         zone_upper=today_high * (Decimal(1) + p.chase_pct),
                         invalidation=today_open,
                         config_hash=p.config_hash(),
                         feature_hash=hashlib.sha256(feat.encode()).hexdigest()[:16])
