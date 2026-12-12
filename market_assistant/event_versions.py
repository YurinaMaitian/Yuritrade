"""事件版本链（规格 v4 §5.2，EV-004）。

- 同一公告的转载：不新增方向分、不再调 LLM（由 dedup_l34 第 3/4 级保证）。
- 无新增事实的新报道：只挂传播记录（related），不建版本。
- 有实质新增事实：create_version() 建 event_version，version+1，
  supersedes_event_id 指回上一版，version_delta 记录差异。
- 更正 / 撤回 / 澄清 / 监管问询：显式版本类型，必须能撤销或削弱原结论。
- 历史信号永久关联当时的事件版本：削弱只改 status，绝不删除/覆盖
  历史行（EV-004）。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Optional

# 显式版本类型（§5.2）。inquiry（监管问询）标 needs_review 但不直接削弱。
VERSION_TYPES = ("correction", "withdrawal", "clarification", "inquiry", "update")

_CORRECTION_HINTS = ("更正", "补充更正", "更正公告", "修订")
_WITHDRAWAL_HINTS = ("撤回", "撤销", "终止", "取消")
_CLARIFICATION_HINTS = ("澄清", "说明", "风险提示", " rumors" )
_INQUIRY_HINTS = ("问询", "关注函", "监管函")


def classify_version_type(title: str, event_type: str) -> Optional[str]:
    """从标题/类型识别显式版本事件；无法识别返回 None（普通 update 或不建版本）。"""
    t = title or ""
    if any(h in t for h in _CORRECTION_HINTS) or event_type == "correction":
        return "correction"
    if any(h in t for h in _WITHDRAWAL_HINTS):
        return "withdrawal"
    if any(h in t for h in _CLARIFICATION_HINTS):
        return "clarification"
    if any(h in t for h in _INQUIRY_HINTS):
        return "inquiry"
    if event_type == "update":
        return "update"
    return None


@dataclass
class VersionResult:
    action: str                 # "versioned" | "weakened" | "review_flagged" | "no_version"
    new_event_id: Optional[str] = None
    version: Optional[int] = None
    weakened_signals: int = 0


def _max_version(conn, base_event_id: str) -> int:
    row = conn.execute(
        "SELECT MAX(version) AS v FROM document_event"
        " WHERE event_id = ? OR supersedes_event_id = ?",
        (base_event_id, base_event_id)).fetchone()
    return int(row["v"] or 1)


def create_version(conn: sqlite3.Connection, base_event_id: str, new_doc_id: str,
                   symbol: Optional[str], event_type: str, title: str,
                   published_at: str, version_type: str,
                   version_delta: str) -> str:
    """建事件新版本（实质新增事实）。返回新 event_id。"""
    if version_type not in VERSION_TYPES:
        raise ValueError(f"未知版本类型: {version_type}")
    new_id = str(uuid.uuid4())
    prev = conn.execute("SELECT * FROM document_event WHERE event_id = ?",
                        (base_event_id,)).fetchone()
    version = (int(prev["version"]) + 1) if prev else 2
    # 沿 supersedes 链取链头，保证整链共享根
    root_id = base_event_id
    while prev and prev["supersedes_event_id"]:
        root_id = prev["supersedes_event_id"]
        prev = conn.execute("SELECT * FROM document_event WHERE event_id = ?",
                            (root_id,)).fetchone()
    conn.execute(
        "INSERT INTO document_event(event_id, doc_id, symbol, event_type,"
        " importance, half_life_minutes, title, published_at, created_at,"
        " run_id, version, supersedes_event_id, status)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (new_id, new_doc_id, symbol, event_type, "high", 240, title,
         published_at, _now(), None, version, root_id, "active"))
    conn.execute(
        "INSERT INTO document_content_version(content_version_id, doc_id,"
        " version, text_sha256, content_version_at, created_at)"
        " VALUES (?,?,?,?,?,?)",
        (str(uuid.uuid4()), new_doc_id, version, _doc_hash(conn, new_doc_id),
         published_at, _now()))
    conn.commit()
    return new_id


def weaken_original(conn: sqlite3.Connection, base_event_id: str,
                    reason: str) -> int:
    """削弱原结论：原事件标 weakened/withdrawn，其 active 信号标 weakened。
    历史行全部保留（EV-004），只改 status。"""
    ev = conn.execute("SELECT * FROM document_event WHERE event_id = ?",
                      (base_event_id,)).fetchone()
    if ev is None:
        raise KeyError(base_event_id)
    new_status = "withdrawn"
    conn.execute("UPDATE document_event SET status = ? WHERE event_id = ?",
                 (new_status, base_event_id))
    cur = conn.execute(
        "UPDATE signal SET status = 'weakened' WHERE event_id = ?"
        " AND status = 'active'", (base_event_id,))
    n = cur.rowcount
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), "event_versions", "event_version_weakened",
         json.dumps({"event_id": base_event_id, "reason": reason,
                     "signals_weakened": n}, ensure_ascii=False)))
    conn.commit()
    # §14.1 P0：原投资逻辑被更正/撤回/澄清证伪 → 立即推送（不等待批量）。
    # 推送失败不得阻断削弱主路径。
    try:
        from .notifications.outbox import enqueue
        _ev = conn.execute("SELECT title, symbol FROM document_event"
                           " WHERE event_id = ?", (base_event_id,)).fetchone()
        _title = (_ev["title"][:40] if _ev else base_event_id)
        _sym = (_ev["symbol"] if _ev and _ev["symbol"] else "")
        enqueue(conn, "qq", f"⚠️ 原结论被削弱：{_title}",
                f"事件版本更新（更正/撤回/澄清）使原结论失效，{n} 条活跃信号已标记 "
                f"weakened。请复核持仓与计划。标的:{_sym}。理由:{reason[:120]}",
                dedup_key=f"weaken:{base_event_id}", priority="p0")
    except Exception:
        pass
    return n


def apply_version(conn: sqlite3.Connection, base_event_id: str, new_doc_id: str,
                  symbol: Optional[str], event_type: str, title: str,
                  published_at: str, version_delta: str) -> VersionResult:
    """§5.2 业务入口：识别版本类型并执行对应动作。

    - correction/withdrawal/clarification：建版本 + 削弱原结论与活跃信号；
    - inquiry：建版本 + 标 needs_review（不直接削弱）；
    - 其余：仅建版本（update）。
    """
    vt = classify_version_type(title, event_type) or "update"
    new_id = create_version(conn, base_event_id, new_doc_id, symbol, event_type,
                            title, published_at, vt, version_delta)
    version = conn.execute("SELECT version FROM document_event WHERE event_id = ?",
                           (new_id,)).fetchone()["version"]
    if vt in ("correction", "withdrawal", "clarification"):
        n = weaken_original(conn, base_event_id, f"{vt}: {version_delta[:200]}")
        return VersionResult(action="weakened", new_event_id=new_id,
                             version=version, weakened_signals=n)
    if vt == "inquiry":
        conn.execute(
            "UPDATE document_event SET status = 'needs_review'"
            " WHERE event_id = ?", (base_event_id,))
        conn.commit()
        return VersionResult(action="review_flagged", new_event_id=new_id,
                             version=version)
    return VersionResult(action="versioned", new_event_id=new_id, version=version)


def active_signals_for(conn: sqlite3.Connection, event_id: str):
    """取该事件当时的活跃信号（回放/审计用，历史版本不可被覆盖）。"""
    return conn.execute(
        "SELECT * FROM signal WHERE event_id = ? ORDER BY created_at",
        (event_id,)).fetchall()


def _doc_hash(conn, doc_id: str) -> str:
    r = conn.execute("SELECT sha256 FROM official_document WHERE doc_id = ?",
                     (doc_id,)).fetchone()
    return r["sha256"] if r else ""


def _now() -> str:
    from .db import utcnow
    return utcnow()
