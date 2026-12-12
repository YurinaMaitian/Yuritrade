"""推送文案渲染层（表现层）：把决策与计划渲染成可读的 QQ 消息。

原则：决策层输出不动（APPROVE/VETO/NO_DECISION+原因码），本层只做
展示增强——引用 plan 的区间/失效价/策略名，VETO 附人话理由。
路由（双群）：
    qq:strategy  只收可行动消息：APPROVE + P0/P1 风险
    qq:ops       全量：简报/NO_DECISION/降级/运维事件
"""

from __future__ import annotations

import sqlite3
from typing import Optional

CHANNEL_STRATEGY = "qq:strategy"
CHANNEL_OPS = "qq:ops"


def _plan_brief(conn: sqlite3.Connection, plan_id: Optional[str]) -> str:
    if not plan_id:
        return ""
    r = conn.execute("SELECT playbook_id, symbol, side, zone_lower_raw,"
                     " zone_upper_raw, invalidation_price_raw, valid_until"
                     " FROM entry_plan WHERE entry_plan_id=?", (plan_id,)).fetchone()
    if r is None:
        return f"计划 {plan_id}（已过期或不存在）"
    return (f"{r['playbook_id']} | {r['symbol']} {r['side']}\n"
            f"区间 {r['zone_lower_raw']} ~ {r['zone_upper_raw']} | "
            f"失效价 {r['invalidation_price_raw']} | 有效至 {r['valid_until'][:16]}")


def render_decision_push(conn: sqlite3.Connection, symbol: str,
                         action: str, reason_code: Optional[str],
                         plan_id: Optional[str],
                         reason_text: Optional[str] = None) -> tuple[str, str]:
    """渲染一条决策推送 → (title, body)。action ∈ APPROVE/VETO/NO_DECISION。"""
    brief = _plan_brief(conn, plan_id)
    if action == "APPROVE":
        return (f"✅ 计划放行：{symbol}",
                f"Trader APPROVE，已按限价单执行\n{brief}")
    if action == "VETO":
        why = reason_text or reason_code or ""
        return (f"🚫 计划被否决：{symbol}",
                f"Trader VETO：{why}\n{brief}")
    # NO_DECISION
    code = reason_code or "NO_VALID_SETUP"
    return (f"⏸️ 无行动：{symbol}",
            f"NO_DECISION（{code}）{('：' + reason_text) if reason_text else ''}"
            f"{'\n' + brief if brief else ''}")


def render_brief_push(title: str, body: str) -> tuple[str, str]:
    """简报/摘要类（运维群全量通道）。"""
    return (f"📋 {title}", body)


def route_channel(priority: str, actionable: bool) -> str:
    """双群路由：可行动/风险 → 策略群；其余（简报/NO_DECISION/降级）→ 运维群。

    P0/P1 无论是否可行动都进策略群（风险必达，§14.1）；
    P2/P3 一律运维群；NO_DECISION 一律运维群（不占注意力）。
    """
    if priority in ("p0", "p1"):
        return CHANNEL_STRATEGY
    if actionable:
        return CHANNEL_STRATEGY
    return CHANNEL_OPS
