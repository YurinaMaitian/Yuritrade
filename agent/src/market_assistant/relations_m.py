"""上下游关系 MVP（v132，spec §12 的瘦身版）：对话登记 → proposed 待审 → 热路径只读。
完整版（entity/entity_alias/证据链/审核流）列 v133；本版先让"关系"有地方住、
能被登记、能被消费。"""
import sqlite3
import uuid
from datetime import datetime, timezone

from .db import audit

DDL = """CREATE TABLE IF NOT EXISTS relation(
 relation_id TEXT PRIMARY KEY, from_symbol TEXT, relation_type TEXT,
 to_symbol TEXT, product TEXT, evidence TEXT,
 status TEXT NOT NULL DEFAULT 'proposed',
 confidence TEXT, source_note TEXT,
 created_by TEXT, created_at TEXT)"""

TYPES = ("upstream", "downstream", "supplier", "customer", "competitor", "peer")


def ensure_relation_table(conn: sqlite3.Connection) -> None:
    conn.execute(DDL)
    conn.commit()


def propose_relation(conn: sqlite3.Connection, from_symbol: str,
                     relation_type: str, to_symbol: str, product: str = "",
                     confidence: str = "", actor: str = "user") -> str:
    """登记关系（默认 proposed——spec §12.4：新关系需审核才进热路径）。"""
    ensure_relation_table(conn)
    rid = f"rel_{uuid.uuid4().hex[:10]}"
    conn.execute(
        "INSERT INTO relation(relation_id, from_symbol, relation_type, to_symbol,"
        " product, evidence, status, confidence, source_note, created_by, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (rid, from_symbol, relation_type, to_symbol, product, None, "proposed",
         confidence, None, actor, datetime.now(timezone.utc).isoformat()))
    conn.commit()
    audit(conn, "relation_proposed", actor="relations",
          detail={"relation_id": rid, "from": from_symbol, "type": relation_type,
                  "to": to_symbol, "by": actor})
    return rid


def related_symbols(conn: sqlite3.Connection, symbol: str,
                    status: str = "active") -> list:
    """一度关系查表（热路径只读，零 LLM 零网络——spec §12.2）。"""
    try:
        rows = conn.execute(
            "SELECT from_symbol, relation_type, to_symbol, product FROM relation"
            " WHERE status=? AND (from_symbol=? OR to_symbol=?)",
            (status, symbol, symbol)).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        other = r["to_symbol"] if r["from_symbol"] == symbol else r["from_symbol"]
        out.append({"symbol": other, "type": r["relation_type"],
                    "product": r["product"] or ""})
    return out


def relations_line(conn: sqlite3.Connection, symbol: str) -> str:
    """剧本/深研注入行：该股已知一度关系（active 才注入，proposed 不打扰模型）。"""
    rels = related_symbols(conn, symbol)
    if not rels:
        return ""
    parts = [f"{r['symbol']}({r['type']}{':' + r['product'] if r['product'] else ''})"
             for r in rels[:5]]
    return "已知产业链关系：" + "、".join(parts)


def list_pending(conn: sqlite3.Connection, limit: int = 20) -> list:
    """待审关系列表（审核工作队列）。"""
    try:
        return [dict(r) for r in conn.execute(
            "SELECT relation_id, from_symbol, relation_type, to_symbol, product,"
            " confidence, created_by, created_at FROM relation WHERE status='proposed'"
            " ORDER BY created_at DESC LIMIT ?", (limit,))]
    except sqlite3.Error:
        return []


def set_status(conn: sqlite3.Connection, relation_id: str, status: str,
               actor: str = "user", reason: str = "") -> bool:
    """审核动作：proposed→active（进剧本素材/热路径）或→rejected（留档不删）。"""
    cur = conn.execute("UPDATE relation SET status=? WHERE relation_id=? AND status='proposed'",
                       (status, relation_id))
    conn.commit()
    if cur.rowcount:
        audit(conn, f"relation_{status}", actor="relations",
              detail={"relation_id": relation_id, "by": actor, "reason": reason[:120]})
        return True
    return False
