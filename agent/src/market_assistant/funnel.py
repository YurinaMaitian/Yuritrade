"""策略漏斗与标准原因码（规格 v4 §8.6.6 / TECH-020）。

每个标的×策略×日聚合各阶段计数，未成交必须带标准原因码，
可下钻到单个 ID。禁止只报笼统 no_signal/no_fill。
"""

from __future__ import annotations

import sqlite3
from typing import Optional

from .db import utcnow

STAGES = ("feature_ready", "setup", "trigger", "entry_plan", "proposal",
          "risk", "order", "fill", "no_fill",
          # v125：批处理治理 stage（as-of 门控/幂等/同票收敛）
          "stale_trigger_skipped", "duplicate_batch_run", "duplicate_same_symbol")

# 标准原因码（§8.6.6，可扩展但必须登记）
NO_FILL_REASONS = (
    "feature_not_ready", "setup_not_found", "trigger_not_ready",
    "entry_zone_not_touched", "agent_rejected", "risk_rejected",
    "price_not_touch", "ttl_expired", "stale_quote", "volume_budget",
    "limit_locked", "suspended", "t1_not_sellable", "duplicate_wake",
    "playbook_disabled", "data_not_validated",
)

# 引擎 reject_reason → 标准原因码映射
REJECT_REASON_MAP = {
    "T+1": "t1_not_sellable",
    "TTL": "ttl_expired",
    "涨停": "limit_locked",
    "跌停": "limit_locked",
    "停牌": "suspended",
    "未知证券规则": "data_not_validated",
    "现金不足": "risk_rejected",
    "限额拦截": "risk_rejected",
    "公司行动": "suspended",
}


def normalize_reason(reject_reason: str) -> str:
    """引擎拒单文案 → 标准原因码。未匹配返回 risk_rejected（保守）。"""
    for key, code in REJECT_REASON_MAP.items():
        if key in (reject_reason or ""):
            return code
    return "risk_rejected"


def record_stage(conn: sqlite3.Connection, day: str, symbol: str,
                 strategy_id: str, stage: str, reason: Optional[str] = None,
                 ref_id: Optional[str] = None) -> None:
    """聚合记录。stage 必须已登记；reason 仅 no_fill/拒单时必填且必须已登记。"""
    assert stage in STAGES, f"未登记 stage: {stage}"
    if reason is not None:
        assert reason in NO_FILL_REASONS, f"未登记原因码: {reason}"
    ref_id = ref_id or ""
    conn.execute(
        "INSERT INTO strategy_funnel_daily(day, symbol, strategy_id, stage, reason,"
        " ref_id, count, created_at) VALUES (?,?,?,?,?,?,1,?)"
        " ON CONFLICT(day, symbol, strategy_id, stage, reason, ref_id)"
        " DO UPDATE SET count = count + 1",
        (day, symbol, strategy_id, stage, reason, ref_id, utcnow()))
    conn.commit()


def record_reject(conn: sqlite3.Connection, day: str, symbol: str,
                  strategy_id: str, reject_reason: str,
                  order_id: Optional[str] = None) -> str:
    """拒单统一落漏斗，返回原因码。"""
    code = normalize_reason(reject_reason)
    record_stage(conn, day, symbol, strategy_id, "no_fill", code, order_id)
    return code


def daily_funnel(conn: sqlite3.Connection, day: str, symbol: str,
                 strategy_id: str) -> dict:
    """单日漏斗视图：各阶段计数（no_fill 按原因细分）。"""
    rows = conn.execute(
        "SELECT stage, reason, SUM(count) AS n FROM strategy_funnel_daily"
        " WHERE day=? AND symbol=? AND strategy_id=? GROUP BY stage, reason",
        (day, symbol, strategy_id)).fetchall()
    out: dict = {s: 0 for s in STAGES}
    reasons: dict[str, int] = {}
    for r in rows:
        out[r["stage"]] += r["n"]
        if r["stage"] == "no_fill" and r["reason"]:
            reasons[r["reason"]] = r["n"]
    out["no_fill_reasons"] = reasons
    return out
