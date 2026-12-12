"""合成压力注入器（v3 §13.3 / SIM-003）。

注入的极端事件走与真实历史完全相同的管线（Collector → Analyzer →
风控 → Broker），但：
- 全部显式标记 source_id='synthetic_*'，统计上与真实历史隔离；
- 传闻类事件遵守 RUM 规则：只有传闻不生成买入；传闻+负方向仅允许
  防守动作；买入方向强制 observe；
- 停牌/涨跌停作用于撮合层（真实引擎语义，非简化计算器）；
- data_gap/late_data 作用于数据流，验证系统对故障的降级。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from .db import audit, utcnow

SYNTHETIC_KINDS = ("rumor", "halt", "limit_up", "limit_down", "data_gap", "late_data")


@dataclass
class SyntheticEvent:
    kind: str
    symbol: str
    visible_at: str                 # 虚拟释放时间
    payload: dict[str, Any] = field(default_factory=dict)


def plan_events(conn: sqlite3.Connection, run_id: str, events: list[SyntheticEvent]) -> None:
    """注册合成事件清单（实验开始前一次性写入）。"""
    for e in events:
        assert e.kind in SYNTHETIC_KINDS, f"未知合成事件类型: {e.kind}"
        conn.execute(
            "INSERT OR REPLACE INTO synthetic_event(run_id, kind, symbol, visible_at,"
            " payload_json, released, created_at) VALUES (?,?,?,?,?,0,?)",
            (run_id, e.kind, e.symbol, e.visible_at,
             json.dumps(e.payload, ensure_ascii=False), utcnow()))
    conn.commit()
    audit(conn, "synthetic_plan_loaded", actor="sim_lab",
          detail={"run_id": run_id, "count": len(events)})


def due_events(conn: sqlite3.Connection, run_id: str, virtual_ts: str) -> list[dict]:
    """到点且未释放的合成事件（并标记已释放）。"""
    rows = conn.execute(
        "SELECT * FROM synthetic_event WHERE run_id=? AND released=0"
        " AND visible_at <= ? ORDER BY visible_at", (run_id, virtual_ts)).fetchall()
    for r in rows:
        conn.execute("UPDATE synthetic_event SET released=1 WHERE run_id=? AND kind=?"
                     " AND symbol=? AND visible_at=?",
                     (run_id, r["kind"], r["symbol"], r["visible_at"]))
    conn.commit()
    return [dict(r) for r in rows]


def apply_rumor(conn: sqlite3.Connection, ev: dict, collector, analyzer, cfg,
                engine, loop, trade_date: str, decision_ts: str,
                run_id: Optional[str] = None) -> Optional[str]:
    """合成传闻 → 文档 → 分析。RUM 规则：正方向强制中性；负方向仅防守。"""
    from .sources.collector import RawDocument
    from .replay_analysis import analyze_document
    payload = json.loads(ev["payload_json"])
    title = payload.get("title", f"[合成传闻] {ev['symbol']} 市场传闻")
    content = payload.get("content", title).encode("utf-8")
    doc = RawDocument(source_id="synthetic_rumor", source_url=f"synthetic://rumor/{uuid.uuid4().hex[:8]}",
                      title=title, published_at=trade_date, content=content,
                      content_type="text/plain", text=content)
    res = collector.ingest(doc)
    conn.execute("UPDATE official_document SET visible_at=? WHERE doc_id=?",
                 (ev["visible_at"], res.doc_id))
    conn.commit()
    if analyzer is None:
        return None
    doc_row = conn.execute("SELECT * FROM official_document WHERE doc_id=?",
                           (res.doc_id,)).fetchone()
    sid = analyze_document(conn, dict(doc_row), analyzer, cfg,
                           allow_reanalysis=True, run_id=run_id)
    if sid is None:
        return None
    row = conn.execute("SELECT direction, reasoning FROM signal WHERE signal_id=?",
                       (sid,)).fetchone()
    direction = int(row["direction"])
    if direction > 0:
        # RUM-001/004：传闻不得触发买入 → 撤销信号方向（保留记录）
        conn.execute("UPDATE signal SET status='observe', reasoning=reasoning||' [合成传闻:买入方向已冻结]'"
                     " WHERE signal_id=?", (sid,))
        conn.commit()
        return None
    # 负方向：防守信号，需持仓才有效（由 loop.on_signal 的 T+1 可卖检查兜底）
    loop.on_signal(sid, trade_date, _last_price(engine, ev["symbol"]),
                   decision_ts=decision_ts)
    return sid


def apply_halt(conn: sqlite3.Connection, ev: dict, engine, prices: dict) -> None:
    """停牌：禁止新订单 + NAV 估值不完整（PT-003 / PT-CA-002 语义）。"""
    engine.account.ca_flags[ev["symbol"]] = "synthetic_halt"
    audit(conn, "synthetic_halt_applied", actor="sim_lab",
          detail={"symbol": ev["symbol"], "visible_at": ev["visible_at"]})


def apply_limit_flag(ev: dict, bars_mod: list, kind: str) -> None:
    """涨/跌停标记：让后续 bar 带上 limit_up/limit_down，撮合层自然拒单。"""
    # 由 runner 在最近一根 bar 上设置（见 runner 实现）


def _last_price(engine, symbol: str):
    fills = [f for f in engine.account.fills if f.symbol == symbol]
    if fills:
        return fills[-1].price
    return Decimal("10.00")
