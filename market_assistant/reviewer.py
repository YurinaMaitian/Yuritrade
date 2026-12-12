"""独立强模型 Reviewer（规格 v5 §22.1 / §22.13 / RVW-004 / AGT-014）。

为什么独立：重大冲突（无新证据翻转、证据对抗、Reviewer 结论分歧）
需要独立于原 Trader 的审阅上下文去挑战原结论，而不是增加一个角色
数量（§22.13）。Reviewer 的一切输出只落审计：
- 不写订单、不改历史信号/EntryPlan/成交
- 不改规则/配置/记忆（程序记忆变更仍走 improvement_proposal）
- cheap_worker 不得冒充强审阅：Reviewer 不可用 → review_pending，
  绝不降级给便宜模型兜底（AGT-014）

两阶段盲审（§22.13）：
  阶段一 blind：只看原始证据包，不见原 Trader 结论 → 独立判断
  阶段二 with_decision：给原结论与理由 → 允许修正但不覆盖历史
队列来源：dual_view 的 flip_flag 审决、decision_validity 的
NEEDS_RECONFIRM、hypothesis 的 active 审批单。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ReviewTask:
    task_id: str
    kind: str                       # flip_audit | needs_reconfirm | hypothesis_approval
    ref_id: str                     # view_id / decision_id / hypothesis_id
    priority: str                   # p0 > p1 > p2
    blind_evidence_json: str = ""   # 阶段一输入（不含原结论）
    original_decision_json: str = ""  # 阶段二才可见


def enqueue_flip_review(conn: sqlite3.Connection, view_id: str,
                        evidence_ids: list[str]) -> str:
    """dual_view 翻转审计入队（needs_reviewer=True 的 view）。"""
    tid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), "reviewer_queue", "review_task_enqueued",
         json.dumps({"task_id": tid, "kind": "flip_audit", "ref_id": view_id,
                     "priority": "p1",
                     "blind_evidence": evidence_ids[:10]}, ensure_ascii=False)))
    conn.commit()
    return tid


def enqueue_reconfirm_review(conn: sqlite3.Connection, decision_id: str,
                             new_event_versions: list[str]) -> str:
    tid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), "reviewer_queue", "review_task_enqueued",
         json.dumps({"task_id": tid, "kind": "needs_reconfirm",
                     "ref_id": decision_id, "priority": "p1",
                     "blind_evidence": new_event_versions[:10]},
                    ensure_ascii=False)))
    conn.commit()
    return tid


def queue(conn: sqlite3.Connection) -> list[ReviewTask]:
    """待审队列（audit 扫描，幂等：同一 ref 未结案的只列一次）。"""
    rows = conn.execute(
        "SELECT detail_json FROM audit_log WHERE action='review_task_enqueued'"
        " ORDER BY at DESC").fetchall()
    tasks, seen = [], set()
    for r in rows:
        d = json.loads(r["detail_json"])
        key = (d["kind"], d["ref_id"])
        if key in seen:
            continue
        done = conn.execute(
            "SELECT 1 FROM audit_log WHERE action='review_task_completed'"
            " AND detail_json LIKE ?", (f'%"ref_id": "{d["ref_id"]}"%',)).fetchone()
        if done:
            continue
        seen.add(key)
        tasks.append(ReviewTask(
            task_id=d["task_id"], kind=d["kind"], ref_id=d["ref_id"],
            priority=d.get("priority", "p2"),
            blind_evidence_json=json.dumps(d.get("blind_evidence", []),
                                           ensure_ascii=False),
            original_decision_json=""))
    return tasks


def submit_verdict(conn: sqlite3.Connection, task_id: str,
                   verdict: str, reason: str, phase: str = "blind",
                   reviewer_model: Optional[str] = None) -> None:
    """Reviewer 结论：uphold / overturn / needs_more_evidence。

    phase=blind 时不得引用原 Trader 结论内容（写入即审计违规）；
    reviewer_model 必须非空——cheap_worker 冒充强审阅即拒（AGT-014）。
    只写审计，不触碰任何业务表（RVW-004）。
    """
    if verdict not in ("uphold", "overturn", "needs_more_evidence"):
        raise ValueError("verdict ∈ uphold/overturn/needs_more_evidence")
    if phase not in ("blind", "with_decision"):
        raise ValueError("phase ∈ blind/with_decision")
    if not reviewer_model:
        raise ValueError("reviewer_model 必填：cheap_worker 不得冒充强审阅（AGT-014）")
    if "cheap" in reviewer_model.lower() or "worker" in reviewer_model.lower():
        raise ValueError("Reviewer 不可用应标 review_pending，不得由 cheap_worker 兜底")
    if phase == "blind" and "trader" in reason.lower() and "结论" in reason:
        raise ValueError("blind 阶段不得引用原 Trader 结论（两阶段盲审纪律）")
    _row = conn.execute(
        "SELECT detail_json FROM audit_log WHERE action='review_task_enqueued'"
        " AND detail_json LIKE ?", (f'%"task_id": "{task_id}"%',)).fetchone()
    _ref = json.loads(_row["detail_json"]).get("ref_id") if _row else None
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), f"reviewer:{reviewer_model}", "review_task_completed",
         json.dumps({"task_id": task_id, "ref_id": _ref, "verdict": verdict,
                     "reason": reason[:400], "phase": phase},
                    ensure_ascii=False)))
    conn.commit()


def resolve_reviewer_model(conn: sqlite3.Connection) -> Optional[str]:
    """取 reviewer_strong 角色绑定（model_roles）；缺失返回 None
    → 调用方必须标 review_pending，不得降级（AGT-014）。"""
    from .model_roles import resolve
    return resolve(conn, "reviewer_strong")


def review_pending_marker(conn: sqlite3.Connection, task_id: str,
                        reason: str) -> None:
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), "reviewer_queue", "review_pending",
         json.dumps({"task_id": task_id, "reason": reason[:200]},
                    ensure_ascii=False)))
    conn.commit()


def _now() -> str:
    from .db import utcnow
    return utcnow()
