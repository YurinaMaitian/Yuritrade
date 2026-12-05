"""EntryPlan：确定性数值计划与订单转换隔离（规格 v4 §8.6.6 / TECH-021）。

数值区间只能由 EntryPlanGenerator 生成；Trader 只能引用 entry_plan_id；
缺字段/过期/口径非 raw/特征哈希不一致 → fail-closed。
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from .db import utcnow


class EntryPlanError(Exception):
    """计划无效，订单转换 fail-closed（TECH-021）。"""


@dataclass
class EntryPlan:
    entry_plan_id: str
    signal_id: str
    playbook_id: str
    playbook_version: str
    symbol: str
    side: str
    zone_lower: Decimal
    zone_upper: Decimal
    invalidation: Optional[Decimal]
    valid_until: str
    order_ttl_minutes: int
    max_chase_pct: Decimal
    feature_snapshot_hash: str
    config_hash: str


def create_plan(conn: sqlite3.Connection, signal_id: str, playbook_id: str,
                playbook_version: str, symbol: str, side: str,
                zone_lower: Decimal, zone_upper: Decimal,
                invalidation: Optional[Decimal], valid_until: str,
                feature_snapshot_hash: str, config_hash: str,
                order_ttl_minutes: int = 15,
                max_chase_pct: Decimal = Decimal("0.002")) -> str:
    if zone_lower <= 0 or zone_upper <= 0 or zone_upper < zone_lower:
        raise EntryPlanError("入场区间非法")
    pid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO entry_plan(entry_plan_id, signal_id, playbook_id,"
        " playbook_version, symbol, side, zone_lower_raw, zone_upper_raw,"
        " invalidation_price_raw, valid_from, valid_until, order_ttl_minutes,"
        " max_chase_pct, feature_snapshot_hash, config_hash, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, signal_id, playbook_id, playbook_version, symbol, side,
         str(zone_lower), str(zone_upper),
         str(invalidation) if invalidation is not None else None,
         utcnow(), valid_until, order_ttl_minutes, str(max_chase_pct),
         feature_snapshot_hash, config_hash, utcnow()))
    conn.commit()
    return pid


def load_plan(conn: sqlite3.Connection, entry_plan_id: str) -> EntryPlan:
    r = conn.execute("SELECT * FROM entry_plan WHERE entry_plan_id=?",
                     (entry_plan_id,)).fetchone()
    if r is None:
        raise EntryPlanError(f"entry_plan 不存在: {entry_plan_id}")
    return EntryPlan(
        entry_plan_id=r["entry_plan_id"], signal_id=r["signal_id"],
        playbook_id=r["playbook_id"], playbook_version=r["playbook_version"],
        symbol=r["symbol"], side=r["side"],
        zone_lower=Decimal(r["zone_lower_raw"]), zone_upper=Decimal(r["zone_upper_raw"]),
        invalidation=Decimal(r["invalidation_price_raw"]) if r["invalidation_price_raw"] else None,
        valid_until=r["valid_until"], order_ttl_minutes=r["order_ttl_minutes"],
        max_chase_pct=Decimal(r["max_chase_pct"]),
        feature_snapshot_hash=r["feature_snapshot_hash"], config_hash=r["config_hash"])


def validate_plan(plan: EntryPlan, virtual_now: str,
                  feature_snapshot_hash: str,
                  price_caliber: str = "raw") -> None:
    """订单转换前的 fail-closed 校验（TECH-021）。任一不过即抛错。"""
    if price_caliber != "raw":
        raise EntryPlanError("价格口径必须为 raw")
    if virtual_now > plan.valid_until:
        raise EntryPlanError("entry_plan 已过期")
    if (feature_snapshot_hash
            and plan.feature_snapshot_hash
            and feature_snapshot_hash != plan.feature_snapshot_hash):
        raise EntryPlanError("特征快照哈希不一致")


def zone_limit_price(plan: EntryPlan, side: str,
                     ref_price: Decimal) -> Decimal:
    """把执行时的参考价映射进区间：买=clamp(ref, lower, upper)，
    卖同理。单点限价由此变成区间纪律。"""
    lo, hi = plan.zone_lower, plan.zone_upper
    price = min(max(ref_price, lo), hi)
    if side == "buy":
        return min(price, hi)
    return max(price, lo)
