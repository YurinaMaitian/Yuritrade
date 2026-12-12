"""产业链关系图谱（规格 P5 / REL 系列）。

- 新关系一律 review_pending，人工批准后生效（new_relation_requires_review）；
- 传导只走 approved 边，max_hops=2（relations.max_hops），热点路径不用 LLM；
- 支持 markdown 快照导出（export_markdown_snapshot=true）。
"""

from __future__ import annotations

import sqlite3
import uuid
from decimal import Decimal
from typing import Optional

from .db import utcnow


class ReviewRequired(Exception):
    """待评审关系不得参与传导。"""


def propose_relation(conn: sqlite3.Connection, event_id: str, linked_event_id: str,
                     link_type: str, weight: Decimal,
                     reviewer: Optional[str] = None,
                     known_from: Optional[str] = None,
                     known_to: Optional[str] = None) -> None:
    """提议关系；reviewer 传入即直接批准（测试/批量导入用），否则待评审。

    known_from/known_to 是该关系**公开可知**的有效期（RPL-005）：
    区别于现实有效期，晚于 known_from 的 as-of 查询不得看到它。
    """
    status = "approved" if reviewer else "review_pending"
    conn.execute(
        "INSERT OR REPLACE INTO event_link(event_id, linked_event_id, link_type,"
        " weight, status, created_at, known_from, known_to) VALUES (?,?,?,?,?,?,?,?)",
        (event_id, linked_event_id, link_type, str(weight), status, utcnow(),
         known_from or utcnow()[:10], known_to))
    conn.commit()


def review_relation(conn: sqlite3.Connection, event_id: str, linked_event_id: str,
                    link_type: str, approve: bool, reviewer: str) -> None:
    new_status = "approved" if approve else "rejected"
    cur = conn.execute(
        "UPDATE event_link SET status = ? WHERE event_id = ? AND linked_event_id = ?"
        " AND link_type = ? AND status = 'review_pending'",
        (new_status, event_id, linked_event_id, link_type))
    conn.commit()
    if cur.rowcount == 0:
        raise ReviewRequired("该关系不存在或已评审")


def affected_events(conn: sqlite3.Connection, seed_event_id: str,
                    max_hops: int = 2, as_of: Optional[str] = None) -> dict[str, int]:
    """从种子事件沿 approved 边传导，返回 event_id → 最短跳数（1..max_hops）。

    as_of 缺省为当前日期；只走 known_from <= as_of 且
    (known_to 为空或 known_to > as_of) 的边（REL-002/RPL-005）。
    """
    as_of = as_of or utcnow()[:10]
    seen: dict[str, int] = {}
    frontier = [(seed_event_id, 0)]
    while frontier:
        node, hop = frontier.pop(0)
        if hop >= max_hops:
            continue
        rows = conn.execute(
            "SELECT linked_event_id FROM event_link WHERE event_id = ?"
            " AND status = 'approved' AND known_from <= ?"
            " AND (known_to IS NULL OR known_to > ?)", (node, as_of, as_of)).fetchall()
        for r in rows:
            nid = r["linked_event_id"]
            if nid not in seen and nid != seed_event_id:
                seen[nid] = hop + 1
                frontier.append((nid, hop + 1))
    return seen


def export_markdown_snapshot(conn: sqlite3.Connection) -> str:
    rows = conn.execute(
        "SELECT * FROM event_link ORDER BY status, event_id").fetchall()
    lines = ["# 产业链关系快照（market_assistant）", "",
             f"导出时间：{utcnow()}", "",
             "| 事件 | 关联事件 | 类型 | 权重 | 状态 |", "|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['event_id']} | {r['linked_event_id']} | {r['link_type']}"
                     f" | {r['weight']} | {r['status']} |")
    return "\n".join(lines)
