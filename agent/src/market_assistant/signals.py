"""信号生成（规格 10.2）：没有原始证据不生成信号；可审计。"""

from __future__ import annotations

import sqlite3
import uuid
from decimal import Decimal
from typing import Optional

from .db import utcnow


class NoEvidenceError(Exception):
    """无 doc_id 的事件不得生成信号（spec 10.2 防自欺）。"""


def create_signal(conn: sqlite3.Connection, event_id: str, doc_id: Optional[str],
                  symbol: str, raw_direction: int, confidence: Decimal,
                  reasoning: str, model_env: str,
                  direction_multiplier: Decimal = Decimal("1")) -> str:
    """方向系数来自配置（policy.direction_multiplier，只做多时 ≤ 1 的折扣）。"""
    if doc_id is None:
        raise NoEvidenceError("没有原始证据的事件不得生成信号")
    direction = int(Decimal(raw_direction) * direction_multiplier)
    signal_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO signal(signal_id, event_id, doc_id, symbol, direction, confidence,"
        " reasoning, model_env, status, created_at) VALUES (?,?,?,?,?,?,?,?, 'active', ?)",
        (signal_id, event_id, doc_id, symbol, direction, str(confidence),
         reasoning, model_env, utcnow()))
    conn.commit()
    return signal_id


def trace_signal(conn: sqlite3.Connection, signal_id: str) -> dict:
    """信号 → 事件 → 文档 → 证据路径/哈希 的完整溯源链。"""
    s = conn.execute("SELECT * FROM signal WHERE signal_id = ?", (signal_id,)).fetchone()
    if s is None:
        raise KeyError(signal_id)
    ev = conn.execute("SELECT * FROM document_event WHERE event_id = ?",
                      (s["event_id"],)).fetchone()
    doc = conn.execute("SELECT * FROM official_document WHERE doc_id = ?",
                       (s["doc_id"],)).fetchone()
    return {"signal": dict(s), "event": dict(ev) if ev else None,
            "document": dict(doc) if doc else None}
