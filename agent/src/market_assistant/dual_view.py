"""持仓双视图与翻转审计（规格 v5 §22.9 / DEC-003~005）。

每次买入审议同时保存两个视角（§22.9）：
- flat_view：假设现在空仓，是否仍接受按当前有效计划新开仓？
- position_view：考虑已有仓位、费用、T+1、可卖数量、组合风险后，
  持有/加仓是否合理？
二者不同不必然是错误，但必须归因到五类之一（§22.9）：
NEW_EVENT_VERSION / PRICE_OR_STRUCTURE_INVALIDATION / TIME_INVALIDATION /
PORTFOLIO_RISK_OR_EXECUTION_CONSTRAINT / NO_MATERIAL_CHANGE

纪律（DEC-003/005）：若动作方向反转而归因仅为 NO_MATERIAL_CHANGE
（"无新证据"），写 flip_flag=1 并审计交 Reviewer——该审计可阻止
无依据加仓/反复横跳，但**不得阻断**新重大风险或预设失效退出
（DEC-005：flip_audit_can_block_predefined_risk_exit=false）。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Optional

DIVERGENCE_CLASSES = (
    "NEW_EVENT_VERSION",
    "PRICE_OR_STRUCTURE_INVALIDATION",
    "TIME_INVALIDATION",
    "PORTFOLIO_RISK_OR_EXECUTION_CONSTRAINT",
    "NO_MATERIAL_CHANGE",
)


class DualViewError(ValueError):
    pass


@dataclass
class ViewResult:
    view_id: str
    flip_flag: bool
    needs_reviewer: bool     # flip_flag=1 → 送 Reviewer


def record_views(conn: sqlite3.Connection, decision_id: str,
                 flat_view: str, position_view: str,
                 divergence_class: str) -> ViewResult:
    """保存双视图。翻转检测：本次观点方向与上一次同一 decision 链
    的 views 相反且归因为 NO_MATERIAL_CHANGE → flip_flag=1。"""
    if divergence_class not in DIVERGENCE_CLASSES:
        raise DualViewError(f"归因必须是 {DIVERGENCE_CLASSES}")
    if not flat_view.strip() or not position_view.strip():
        raise DualViewError("flat_view/position_view 必填（DEC-002）")
    prev = conn.execute(
        "SELECT flat_view, position_view, divergence_class FROM position_view"
        " WHERE decision_id=? ORDER BY created_at DESC LIMIT 1",
        (decision_id,)).fetchone()
    flip = False
    if prev and _flipped(prev["flat_view"], prev["position_view"],
                         flat_view, position_view) and \
            divergence_class == "NO_MATERIAL_CHANGE":
        flip = True
    vid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO position_view(view_id, decision_id, flat_view,"
        " position_view, divergence_class, flip_flag, created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (vid, decision_id, flat_view, position_view, divergence_class,
         1 if flip else 0, _now()))
    if flip:
        conn.execute(
            "INSERT INTO audit_log(at, actor, action, detail_json)"
            " VALUES (?,?,?,?)",
            (_now(), "dual_view", "decision_flip_without_new_evidence",
             json.dumps({"decision_id": decision_id, "view_id": vid,
                         "prev_class": prev["divergence_class"]},
                        ensure_ascii=False)))
    conn.commit()
    return ViewResult(view_id=vid, flip_flag=flip, needs_reviewer=flip)


def _flipped(pf, pp, nf, np_) -> bool:
    """方向反转判定：两视角立场词互换（接受↔拒绝/加↔减/持↔退）。"""
    def stance(*texts):
        t = " ".join(texts)
        pos = any(k in t for k in ("接受", "加仓", "买入", "持有", "维持"))
        neg = any(k in t for k in ("拒绝", "减仓", "卖出", "退出", "回避"))
        return "pos" if pos and not neg else ("neg" if neg and not pos else "?")
    return stance(pf, pp) != "?" and stance(nf, np_) != "?" and \
        stance(pf, pp) != stance(nf, np_)


def reviewer_verdict(conn: sqlite3.Connection, view_id: str,
                     verdict: str, reason: str) -> None:
    """Reviewer 结论落库（只审不改历史；DEC-003/RVW-004）。"""
    if verdict not in ("uphold", "overturn", "needs_more_evidence"):
        raise DualViewError("verdict ∈ uphold/overturn/needs_more_evidence")
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), "reviewer", "flip_review_verdict",
         json.dumps({"view_id": view_id, "verdict": verdict,
                     "reason": reason[:300]}, ensure_ascii=False)))
    conn.commit()


def _now() -> str:
    from .db import utcnow
    return utcnow()
