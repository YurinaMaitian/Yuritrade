"""Trader 受控记忆（规格 v5 §22.11 / MEM-001~005）。

五类记忆，写入与检索各有闸门：
- working    工作记忆：有 TTL（valid_to 必填），随 run 隔离，不自动长期化
- episodic   情节记忆：历史论点/决策/结果/翻转，保存来源与可知时间
- user_profile 用户画像：只由明确确认或人工审批写入（MEM-004），
             单次对话情绪不得推断画像
- semantic   语义知识：必须有可回查证据与版本；反思文本不得直接写入
             （MEM-003：只能先生成 improvement_proposal）
- procedural 程序记忆（策略代码/配置/提示词）：approval_status=approved
             才生效，且需测试+样本外验证记录（§22.11）

检索闸门（MEM-002）：known_from <= as_of AND (valid 窗口含 as_of)
AND (run 匹配或 semantic/user_profile 全局)——未来形成的记忆永远
不可被过去决策读取；用户可查每次决策实际引用了哪些 memory_id。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Optional

MEMORY_TYPES = ("working", "episodic", "user_profile", "semantic", "procedural")
GLOBAL_TYPES = ("semantic", "user_profile")     # 跨 run 可读
REQUIRES_APPROVAL = ("user_profile", "procedural")


class MemoryError(ValueError):
    pass


@dataclass
class RetrievalResult:
    memories: list = field(default_factory=list)
    blocked_future: int = 0        # 因 as-of 闸门被拒的未来记忆数（MEM-002 审计）


def write_memory(conn: sqlite3.Connection, memory_type: str, content: str,
                 run_id: Optional[str] = None,
                 source_ids: Optional[list] = None,
                 observed_at: Optional[str] = None,
                 known_from: Optional[str] = None,
                 valid_to: Optional[str] = None,
                 created_by: str = "trader") -> str:
    """写入记忆，类型专属闸门：
    - working：valid_to 必填（TTL），run_id 必填
    - semantic：source_ids 非空（可回查证据）
    - user_profile/procedural：approval_status=pending，待人工审批
    """
    if memory_type not in MEMORY_TYPES:
        raise MemoryError(f"memory_type ∈ {MEMORY_TYPES}")
    if not content.strip():
        raise MemoryError("content 必填")
    if memory_type == "working":
        if not valid_to:
            raise MemoryError("working 记忆必须带 valid_to（TTL，§22.11）")
        if not run_id:
            raise MemoryError("working 记忆必须 run 隔离")
    if memory_type == "semantic" and not source_ids:
        raise MemoryError("semantic 记忆必须有可回查证据 source_ids（§22.11）")
    if memory_type in ("episodic",) and not known_from:
        raise MemoryError("episodic 记忆必须 known_from（结果何时公开可知）")
    mid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO trader_memory(memory_id, memory_type, run_id, owner_id,"
        " content, confidence_status, source_ids_json, source_hashes_json,"
        " observed_at, known_from, valid_from, valid_to, created_at,"
        " created_by, approval_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (mid, memory_type, run_id, "trader", content, "unverified",
         json.dumps(source_ids or [], ensure_ascii=False), "[]",
         observed_at, known_from, None, valid_to, _now(),
         created_by,
         "pending" if memory_type in REQUIRES_APPROVAL else "auto"))
    conn.commit()
    return mid


def approve_memory(conn: sqlite3.Connection, memory_id: str,
                   actor: str) -> None:
    """user_profile/procedural 的人工审批（MEM-004/§22.11）。"""
    row = conn.execute("SELECT memory_type, approval_status FROM trader_memory"
                       " WHERE memory_id=?", (memory_id,)).fetchone()
    if row is None:
        raise KeyError(memory_id)
    if row["memory_type"] not in REQUIRES_APPROVAL:
        raise MemoryError(f"{row['memory_type']} 无需审批")
    conn.execute("UPDATE trader_memory SET approval_status='approved'"
                 " WHERE memory_id=?", (memory_id,))
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), actor, "memory_approved",
         json.dumps({"memory_id": memory_id}, ensure_ascii=False)))
    conn.commit()


def reflection_to_proposal(conn: sqlite3.Connection, reflection_text: str,
                         source_review_id: str, problem_class: str,
                         actor: str = "reviewer") -> str:
    """MEM-003：复盘反思只能生成改进提案，不得直接写入语义记忆或
    修改生产配置。提案需回归+样本外验证+用户批准后才是程序记忆。"""
    pid = f"PROP-{uuid.uuid4().hex[:8]}"
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), actor, "improvement_proposal_created",
         json.dumps({"proposal_id": pid, "source_review_id": source_review_id,
                     "problem_class": problem_class,
                     "reflection": reflection_text[:500],
                     "status": "pending_regression_and_user_approval"},
                    ensure_ascii=False)))
    conn.commit()
    return pid


def retrieve(conn: sqlite3.Connection, as_of: str, run_id: str,
             types: Optional[tuple] = None) -> RetrievalResult:
    """as-of 检索（MEM-002）。known_from 缺失 → 按 created_at 保守，
    两者都晚于 as_of → 拒并计数。"""
    q = ("SELECT * FROM trader_memory WHERE"
         " (memory_type IN ('semantic','user_profile') OR run_id IS ?)")
    params: list = [run_id]
    if types:
        q += " AND memory_type IN (%s)" % ",".join("?" * len(types))
        params += list(types)
    q += (" AND (approval_status != 'pending')"
          " AND (valid_to IS NULL OR valid_to >= ?)")
    params.append(as_of[:10])
    rows = conn.execute(q, params).fetchall()
    out, blocked = [], 0
    for r in rows:
        kf = r["known_from"] or (r["created_at"] or "")[:10]
        vf = r["valid_from"] or "0000-01-01"
        if kf > as_of[:10] or vf > as_of[:10]:
            blocked += 1              # 未来形成的记忆不可被过去读取
            continue
        out.append(dict(r))
    if blocked:
        conn.execute(
            "INSERT INTO audit_log(at, actor, action, detail_json)"
            " VALUES (?,?,?,?)",
            (_now(), "memory_gate", "future_memory_blocked",
             json.dumps({"as_of": as_of, "run_id": run_id, "blocked": blocked},
                        ensure_ascii=False)))
        conn.commit()
    return RetrievalResult(memories=out, blocked_future=blocked)


def cited_memory_ids(conn: sqlite3.Connection, decision_id: str) -> list:
    """MEM-005：某次决策实际引用的记忆（供用户查看来源）。"""
    rows = conn.execute(
        "SELECT detail_json FROM audit_log WHERE action='decision_memory_refs'"
        " AND detail_json LIKE ?", (f'%{decision_id}%',)).fetchall()
    ids: list = []
    for r in rows:
        ids += json.loads(r["detail_json"]).get("memory_ids", [])
    return ids


def cite_memories(conn: sqlite3.Connection, decision_id: str,
                  memory_ids: list, actor: str = "trader") -> None:
    if not memory_ids:
        raise MemoryError("未引用记忆不得伪装成决策依据（MEM-005）")
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), actor, "decision_memory_refs",
         json.dumps({"decision_id": decision_id, "memory_ids": memory_ids},
                    ensure_ascii=False)))
    conn.commit()


def _now() -> str:
    from .db import utcnow
    return utcnow()
