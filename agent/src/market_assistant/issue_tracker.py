"""议题跟踪（v111：模块自 topic_watch 更名为 issue_tracker——
旧 topic_watch 为投顾议题模块（同名冲突修复）；表 tracked_issue 等保持。
原 docstring v96-MVP，2026-12-08）：跨日事件树的最小骨架。

自动立项：critical 解读卡按主题聚合（theme + 周桶去重）→ tracked_issue；
通用节点模板（官方回应/后续披露/市场反应/监管动作）；结案记校准。
完整的 HOI4 焦点树前端与人工立项 API 为后续版本——本版先把"跨天关注"
的数据骨架和自动立项跑起来。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone, timedelta

from .db import audit

TZ8 = timezone(timedelta(hours=8))

# 通用节点模板（预写；具体议题可在后续版本覆盖）
NODE_TEMPLATES = [
    ("官方回应", "当事人/监管/公司官方声明或公告"),
    ("后续披露", "订单/合作/业绩等实质进展披露"),
    ("市场反应", "板块/个股放量异动确认"),
    ("监管动作", "问询函/停牌核查/风险提示"),
]


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS tracked_issue(
        issue_id TEXT PRIMARY KEY, title TEXT, symbol TEXT,
        status TEXT DEFAULT 'monitoring',   -- monitoring | escalated | closed
        source_card_id TEXT, week_bucket TEXT,
        created_at TEXT, closed_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS issue_node(
        node_id TEXT PRIMARY KEY, issue_id TEXT, definition TEXT, required_tier TEXT,
        achieved_at TEXT, evidence_json TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS issue_signal(
        id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id TEXT, signal_json TEXT, created_at TEXT)""")
    conn.commit()


def _week_bucket(day: str) -> str:
    y, m, d = int(day[:4]), int(day[5:7]), int(day[8:10])
    iso = datetime(y, m, d).isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def auto_create(conn: sqlite3.Connection, day: str = None) -> dict:
    """从当日 critical 解读卡自动立项（theme+周桶去重），写通用节点模板。"""
    ensure_tables(conn)
    if day is None:
        day = datetime.now(TZ8).strftime("%Y-%m-%d")
    try:
        rows = conn.execute(
            "SELECT card_id, theme, what FROM event_card"
            " WHERE created_at LIKE ? AND importance='critical'",
            (day + "%",)).fetchall()
    except sqlite3.Error:
        return {"created": 0, "reason": "no_event_card"}
    created = 0
    for r in rows:
        title = (r["theme"] or "").strip()[:60] or "未命名议题"
        bucket = _week_bucket(day)
        key = hashlib.sha1(f"{title}|{bucket}".encode()).hexdigest()[:16]
        if conn.execute("SELECT 1 FROM tracked_issue WHERE issue_id=?",
                        (f"auto_{key}",)).fetchone():
            continue
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO tracked_issue(issue_id, title, symbol, status, source_card_id,"
            " week_bucket, created_at) VALUES(?,?,?,?,?,?,?)",
            (f"auto_{key}", title, None, "monitoring", r["card_id"], bucket, now))
        for name, desc in NODE_TEMPLATES:
            conn.execute(
                "INSERT INTO issue_node(node_id, issue_id, definition, required_tier)"
                " VALUES(?,?,?,?)",
                (f"auto_{key}:{name}", f"auto_{key}", f"{name}：{desc}", "official_or_tier1"))
        conn.commit()
        created += 1
        audit(conn, "tracked_issue_created", actor="topic_watch",
              detail={"issue_id": f"auto_{key}", "title": title, "card_id": r["card_id"]})
    return {"created": created, "scanned": len(rows)}


def close_issue(conn: sqlite3.Connection, issue_id: str, verdict: str) -> None:
    """结案：记校准结论（verdict 自由文本），状态 closed。"""
    ensure_tables(conn)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute("UPDATE tracked_issue SET status='closed', closed_at=? WHERE issue_id=?",
                 (now, issue_id))
    conn.execute("INSERT INTO issue_signal(issue_id, signal_json, created_at) VALUES(?,?,?)",
                 (issue_id, json.dumps({"type": "close", "verdict": verdict[:300]}, ensure_ascii=False), now))
    conn.commit()
    audit(conn, "tracked_issue_closed", actor="topic_watch",
          detail={"issue_id": issue_id, "verdict": verdict[:120]})
