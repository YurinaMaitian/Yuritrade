"""技术基线 technical_baseline_v1（规格 §20.1）：MA20 持仓/退出规则。

- 收盘价 < MA20 → 下一可交易时点退出（只做多）；
- MA20 高于 5 个交易日前 MA20 才视为多头环境（记录，不强制）；
- 纯规则、不读消息正文、不用 LLM 选股；
- 退出信号需要证据链：技术规则本身注册为一条官方文档（版本化定义即证据）。
"""

from __future__ import annotations

import hashlib
import sqlite3
from decimal import Decimal
from typing import Optional


def ma20(closes: list[Decimal]) -> Optional[Decimal]:
    """最近 20 个收盘的简单均值；不足 20 返回 None（样本不足不交易）。"""
    if len(closes) < 20:
        return None
    return sum(closes[-20:], Decimal("0")) / Decimal(20)


def ensure_baseline_document(conn: sqlite3.Connection) -> str:
    """技术基线定义注册为证据文档（一次注册，幂等）。"""
    row = conn.execute(
        "SELECT doc_id FROM official_document WHERE source_id = 'technical_baseline'"
    ).fetchone()
    if row:
        return row["doc_id"]
    definition = ("technical_baseline_v1: exit when close < MA20(20 daily closes); "
                  "long environment when MA20 > MA20 five sessions ago; "
                  "long-only, no LLM stock selection, no message body.")
    digest = hashlib.sha256(definition.encode()).hexdigest()
    from .db import utcnow
    import uuid
    doc_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO official_document(doc_id, source_id, source_url, sha256, path,"
        " content_type, published_at, title, fetched_at, dedup_key, visible_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (doc_id, "technical_baseline", "internal://technical_baseline_v1", digest,
         "internal", "text/plain", utcnow()[:10], "technical_baseline_v1 定义",
         utcnow(), "tech-baseline-v1", "1970-01-01T00:00:00"))
    conn.commit()
    return doc_id


def technical_exit_signal(conn: sqlite3.Connection, symbol: str, closes: list[Decimal],
                          direction_multiplier: Decimal = Decimal("1")) -> Optional[str]:
    """收盘价跌破 MA20 → 生成 -1 方向信号（带技术基线证据）。持仓检查由调用方做。"""
    m = ma20(closes)
    if m is None:
        return None
    if closes[-1] >= m:
        return None
    # 当日是否已生成过技术退出信号（同日不重复）
    today = closes and None
    doc_id = ensure_baseline_document(conn)
    row = conn.execute(
        "SELECT s.signal_id FROM signal s JOIN document_event e ON s.event_id = e.event_id"
        " WHERE s.doc_id = ? AND s.symbol = ? AND s.status = 'active'"
        " ORDER BY s.created_at DESC LIMIT 1", (doc_id, symbol)).fetchone()
    if row:
        return None
    import uuid as _uuid
    from .db import utcnow
    event_id = str(_uuid.uuid4())
    conn.execute(
        "INSERT INTO document_event(event_id, doc_id, symbol, event_type, importance,"
        " half_life_minutes, title, published_at, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (event_id, doc_id, symbol, "other", "normal", 240,
         f"{symbol} 收盘跌破 MA20({m.quantize(Decimal('0.01'))})", utcnow()[:10], utcnow()))
    conn.commit()
    from . import signals as ma_signals
    return ma_signals.create_signal(
        conn, event_id=event_id, doc_id=doc_id, symbol=symbol, raw_direction=-1,
        confidence=Decimal("0.5"),
        reasoning=f"technical_baseline_v1：收盘 {closes[-1]} < MA20 {m.quantize(Decimal('0.01'))}，规则退出（未校准）",
        model_env="RULES", direction_multiplier=direction_multiplier)
