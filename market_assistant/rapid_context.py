"""rapid_context.py — 快推后的异步补充解读（v211，2026-12-11）。

规格 §17B.2 四通道之 RAPID_CONTEXT：FLASH_ALERT 先把原文推出去（不等 LLM），
本模块异步补方向/反证/注意，作为同一事件线程的跟进消息。原文直推永远优先，
LLM 失败只审计不阻塞、pending 留待重试。
"""

from __future__ import annotations

import json
import sqlite3
import uuid

PROMPT_VERSION = "rapid_context_v1"

DDL = """
CREATE TABLE IF NOT EXISTS rapid_context (
  ctx_id TEXT PRIMARY KEY,
  discovery_id TEXT NOT NULL UNIQUE,
  notif_id TEXT,
  title TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  payload_json TEXT,
  created_at TEXT NOT NULL,
  processed_at TEXT
);
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "direction": {"type": "string", "enum": ["利好", "利空", "中性", "未知"]},
        "summary": {"type": "string"},
        "counter": {"type": "string"},
        "confidence": {"type": "string", "enum": ["low", "mid", "high"]},
    },
    "required": ["direction", "summary", "counter", "confidence"],
}

_DIRECTIONS = ("利好", "利空", "中性", "未知")


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(DDL)
    conn.commit()


def _utcnow() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def queue_for(conn: sqlite3.Connection, discovery_id: str, notif_id: str,
              title: str) -> bool:
    """快推入队成功后登记补充任务。UNIQUE(discovery_id) 幂等；首次登记审计。"""
    from .db import audit
    ensure_table(conn)
    cur = conn.execute(
        "INSERT OR IGNORE INTO rapid_context"
        " (ctx_id, discovery_id, notif_id, title, status, created_at)"
        " VALUES (?,?,?,?, 'pending', ?)",
        (f"rc_{uuid.uuid4().hex[:12]}", discovery_id, notif_id,
         (title or "")[:200], _utcnow()))
    if cur.rowcount > 0:
        audit(conn, "rapid_context_queued", actor="rapid_context",
              detail={"discovery_id": discovery_id, "notif_id": notif_id})
    conn.commit()
    return cur.rowcount > 0


def build_prompt(title: str) -> str:
    return (
        "你是快讯补充解读员。以下是一条刚直推的快讯标题（来源为快媒体 L3，"
        "未经核实）：\n" + (title or "")[:200] + "\n"
        "纪律：只基于标题文本判断，不臆测未出现的事实；不预测价格；"
        "输出严格 JSON：direction（利好/利空/中性/未知，对持仓者的方向）、"
        "summary（≤60 字，一句依据，须含主体/数字之一）、counter（≤60 字，"
        "反证/注意/需核实点，没有则写'标题信息有限，待官方确认'）、"
        "confidence（low/mid/high）。JSON 之外不要任何文字。")


def process_pending(conn: sqlite3.Connection, analyzer, budget: int = 3) -> dict:
    """处理积压的补充任务（最旧优先，每轮预算上限）。LLM 失败标 failed 可重试。"""
    from .db import audit
    from .notifications.outbox import enqueue
    ensure_table(conn)
    rows = conn.execute(
        "SELECT ctx_id, discovery_id, notif_id, title FROM rapid_context"
        " WHERE status='pending' ORDER BY created_at LIMIT ?",
        (int(budget),)).fetchall()
    done = failed = pushed = 0
    for r in rows:
        ctx_id, did, notif_id, title = r[0], r[1], r[2], r[3]
        try:
            res = analyzer.analyze("rapid_context", build_prompt(title), SCHEMA)
            ok = getattr(res, "ok", False)
            data = getattr(res, "structured", None) if ok else None
            if not data:
                raise RuntimeError(getattr(res, "error", "not_ok")[:120])
        except Exception as exc:
            conn.execute("UPDATE rapid_context SET status='failed',"
                         " processed_at=? WHERE ctx_id=?",
                         (_utcnow(), ctx_id))
            audit(conn, "rapid_context_failed", actor="rapid_context",
                  detail={"ctx_id": ctx_id, "error": str(exc)[:200]})
            conn.commit()
            failed += 1
            continue
        direction = data.get("direction", "未知")
        if direction not in _DIRECTIONS:
            direction = "未知"
        summary = str(data.get("summary", ""))[:80]
        counter = str(data.get("counter", ""))[:80]
        confidence = str(data.get("confidence", "low"))[:8]
        payload = {"direction": direction, "summary": summary,
                   "counter": counter, "confidence": confidence,
                   "prompt_version": PROMPT_VERSION}
        body = (f"方向：{direction}（置信 {confidence}）\n依据：{summary}"
                f"\n注意：{counter}")
        enqueue(conn, "qq:strategy",
                f"[补充解读] {direction}｜{(title or '')[:36]}", body,
                f"rctx:{ctx_id}", priority="p2")
        conn.execute("UPDATE rapid_context SET status='done',"
                     " payload_json=?, processed_at=? WHERE ctx_id=?",
                     (json.dumps(payload, ensure_ascii=False), _utcnow(), ctx_id))
        conn.commit()
        pushed += 1
        done += 1
    return {"pending": len(rows), "done": done, "failed": failed, "pushed": pushed}


def run_once(conn: sqlite3.Connection, budget: int = 3) -> dict:
    """flash_watch 循环入口：惰性构造 cheap 档 Analyzer；构造失败只审计不炸。"""
    from .db import audit
    try:
        from .llm.analyzer import Analyzer
        analyzer = Analyzer()
    except Exception as exc:
        audit(conn, "rapid_context_unavailable", actor="rapid_context",
              detail={"error": str(exc)[:200]})
        conn.commit()
        return {"processed": 0, "unavailable": True}
    return process_pending(conn, analyzer, budget=budget)
