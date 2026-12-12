"""财务事实（规格 P5 / FIN 系列）。

PIT 安全：数值按公告日生效，同一 (symbol, period, metric) 新公告产生
新版本而非覆盖旧值（可重放任意历史时点）。未知指标/缺失值一律返回
None——禁止自动变 0（防自欺）。
"""

from __future__ import annotations

import sqlite3
import uuid
from decimal import Decimal
from typing import Optional

from .db import utcnow


class NoEvidenceError(Exception):
    """无 source_doc_id 的财务数据不得入库。"""


def record_fact(conn: sqlite3.Connection, symbol: str, period: str, metric: str,
                value: Decimal, unit: str, announced_at: str,
                source_doc_id: Optional[str] = None) -> str:
    if source_doc_id is None:
        raise NoEvidenceError("财务事实必须有公告证据（source_doc_id）")
    row = conn.execute(
        "SELECT MAX(version) AS v FROM financial_fact WHERE symbol=? AND period=?"
        " AND metric=?", (symbol, period, metric)).fetchone()
    version = (row["v"] or 0) + 1
    fact_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO financial_fact(fact_id, symbol, period, metric, value, unit,"
        " announced_at, source_doc_id, version, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (fact_id, symbol, period, metric, str(value), unit, announced_at,
         source_doc_id, version, utcnow()))
    conn.commit()
    return fact_id


def get_fact(conn: sqlite3.Connection, symbol: str, period: str, metric: str,
             as_of: Optional[str] = None) -> Optional[Decimal]:
    """取某时点上生效的值；as_of 为公告日口径（PIT）。未知返回 None。"""
    sql = ("SELECT value FROM financial_fact WHERE symbol=? AND period=? AND metric=?"
           " AND announced_at <= ? ORDER BY version DESC LIMIT 1")
    params: tuple = (symbol, period, metric, as_of or utcnow()[:10])
    row = conn.execute(sql, params).fetchone()
    return Decimal(row["value"]) if row else None
