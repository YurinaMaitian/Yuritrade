"""Composer：字典序裁决（投顾三层融合 v0.2 §6，无神分）。

裁决顺序（不可调，无权重）：
  第一序：政策否决（公告级 -1 且命中 chain → 回避；传闻级 → 降一档+复核）
  第二序：结构基档（A=推荐 / B=观察 / C=回避）
  第三序：资金语境调档（±1 档封顶，ceiling=观察；floor 不动回避）
同档排序键固定：struct_grade → date → symbol（评审遗留小修③，代码钉死）。

policy_density 升档经 active_threshold 闸门：假设未 active → 不升档。
composer 产出=候选分档清单，止于 nightly 深研/盘前计划（§6.2 边界）。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Optional

TIERS = ("推荐", "观察", "回避")
_BASE_TIER = {"A": "推荐", "B": "观察", "C": "回避"}
_SHIFT = {"推荐": 0, "观察": 1, "回避": 2}


@dataclass
class Adjudication:
    tier: str
    reason: str                    # 四段理由链
    policy_action: str = "none"    # none|veto|reconfirm|density_uplift
    shifts: list = field(default_factory=list)


def _reconfirm(tier):
    order = ["推荐", "观察", "回避"]
    return order[min(_SHIFT[tier] + 1, 2)]


def adjudicate(conn: sqlite3.Connection, candidate: dict,
               policy_event: Optional[dict] = None,
               capital_ctx: Optional[dict] = None) -> Adjudication:
    """单候选裁决。policy_event: {direction, certainty, chain_hit};
    capital_ctx: {xiaozhuanda_eligible, l1_active, slope}。"""
    from .chan_candidate import validate_candidate, is_policy_uplift_eligible
    validate_candidate(candidate)
    ann = candidate["struct_annotation"]
    lv = candidate["levels"]
    shifts: list = []
    policy_action = "none"

    # —— 第一序：政策否决 ——
    tier = _BASE_TIER[ann["struct_grade"]]
    if policy_event and policy_event.get("chain_hit"):
        d, cert = policy_event.get("direction", 0), policy_event.get("certainty", "小作文")
        if d == -1 and cert == "公告":
            return Adjudication("回避",
                _reason(candidate, "公告级利空命中产业链 → 硬否决",
                        lv, policy_action="veto"),
                policy_action="veto")
        if d == -1 and cert == "媒体传闻":
            tier = _reconfirm(tier)
            policy_action = "reconfirm"
            shifts.append("传闻级利空：降一档+复核任务")

    # —— 第三序（在基档上）：资金语境调档，ceiling=观察 ——
    uplift = False
    if capital_ctx and capital_ctx.get("xiaozhuanda_eligible") and \
            capital_ctx.get("l1_active"):
        from .hypotheses import POLICY_DENSITY_ID, active_threshold
        if active_threshold(conn, POLICY_DENSITY_ID):
            new_shift = max(_SHIFT[tier] - 1, _SHIFT["观察"])   # 最多升到观察
            if new_shift < _SHIFT[tier]:
                tier = ["推荐", "观察", "回避"][new_shift]
                uplift = True
                policy_action = "density_uplift"
                shifts.append("小转大预警（假设已 active）：升一档，封顶观察")
    if capital_ctx and capital_ctx.get("slope") == "收缩" and tier == "推荐":
        tier = "观察"
        shifts.append("资金斜率收缩：推荐降观察")

    return Adjudication(tier, _reason(candidate, "；".join(shifts) or "无调档",
                                      lv, policy_action=policy_action),
                        policy_action=policy_action, shifts=shifts)


def sort_key(c: dict):
    """同档排序键固定（struct_grade → date → symbol），不可调。"""
    g = c["struct_annotation"]["struct_grade"]
    return ({"A": 0, "B": 1, "C": 2}[g], c["date"], c["symbol"])


def _reason(cand: dict, policy_line: str, lv: dict, policy_action: str) -> str:
    ann = cand["struct_annotation"]
    return (
        f"[候选] {cand['date']} {ann['type']}（{ann['struct_grade']}级，"
        f"{ann['level']}，{ann['divergence_state']}）\n"
        f"[结构] levels={lv['config_hash']}（{lv['levels_source']}）\n"
        f"[政策] {policy_line or '无命中'}\n"
        f"[资金] actor_attribution=unknown；L1 事件见 composer 输入\n"
        f"[结论] 失效条件：{lv['invalidation']}"
    )


def adjudicate_batch(conn, candidates, policy_events=None, capital_ctxs=None):
    """批量裁决+固定排序键输出（候选分档清单——composer 的终点）。"""
    policy_events = policy_events or {}
    capital_ctxs = capital_ctxs or {}
    out = []
    for c in candidates:
        pe = policy_events.get(c["symbol"])
        cc = capital_ctxs.get(c["symbol"])
        out.append((c, adjudicate(conn, c, pe, cc)))
    out.sort(key=lambda x: sort_key(x[0]))
    return out
