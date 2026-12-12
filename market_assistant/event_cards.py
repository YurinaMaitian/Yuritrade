"""解读卡（v72-MVP，2026-12-07 规划拍板）：发现→分诊→**解读**→确定性唤醒 的第三环。

消费 v74 分诊的 deep_read_recommendation 标记：对值得深读的快讯用 cheap worker（已过
Gate 1 的 deepseek）产出结构化解读卡（what/why/watch/实体/影响标的），入库供简报引用
与下游检索；随后由**确定性规则**判定是否唤醒 Trader（§5.7+拍板扩展）——
LLM 只产卡，永不自行唤醒/下单。

唤醒规则（MVP 版，全确定性）：
    actionability ∈ {trader_review, position_risk}  → 记 wake 审计（持仓相关时
        由 live_review 的既有审议路径接管实际 Trader 调用——无持仓则留审计待办）
    其余                                              → 仅归档（archive）
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from typing import Optional

from .db import audit

CARD_SCHEMA = {
    "type": "object",
    "properties": {
        "theme": {"type": "string"},
        "what": {"type": "string"},
        "why": {"type": "string"},
        "watch": {"type": "string"},
        "entities": {"type": "array", "items": {"type": "string"}},
        "affected_symbols": {"type": "array", "maxItems": 8, "items": {
            "type": ["string", "object"],
            "properties": {"symbol": {"type": "string"},
                           "direction": {"type": "string"}},   # v137：受益/承压/中性
        }},
        "relations": {"type": "array", "maxItems": 3, "items": {
            "type": "object", "required": ["from", "to", "type"],
            "properties": {"from": {"type": "string"}, "to": {"type": "string"},
                           "type": {"type": "string"}, "product": {"type": "string"},
                           "evidence": {"type": "string"}, "confidence": {"type": "string"}}}},
    },
    "required": ["theme", "what", "why", "watch"],
}


def _to_utc(now_iso: str) -> str:
    """v82：LiveReview 传本地无时区串——存库前统一转 UTC（显示层 _cst 只转一次，
    根治 21:30 被显示成次日 05:30 的双转换）。"""
    from datetime import datetime, timezone, timedelta
    dt = datetime.fromisoformat(str(now_iso).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
    return dt.astimezone(timezone.utc).isoformat()


def ensure_table(conn: sqlite3.Connection) -> None:
    # v148：老库迁移——CREATE IF NOT EXISTS 不会给既有表补列（12-09 sweep 34 连崩实案：
    # 旧 event_card 无 relations_json 列，interpret INSERT 全崩）
    _cols = [r[1] for r in conn.execute("PRAGMA table_info(event_card)")]
    if _cols and "relations_json" not in _cols:
        conn.execute("ALTER TABLE event_card ADD COLUMN relations_json TEXT")
        conn.commit()
    conn.execute("""CREATE TABLE IF NOT EXISTS event_card(
        card_id TEXT PRIMARY KEY,
        discovery_id TEXT NOT NULL,
        symbol TEXT,
        theme TEXT,
        what TEXT,
        why TEXT,
        watch TEXT,
        entities_json TEXT,
        affected_symbols_json TEXT,
        relations_json TEXT,
        importance TEXT,
        actionability TEXT,
        wake_status TEXT DEFAULT 'archive',   -- archive | wake_logged | escalated
        model_env TEXT,
        cost_cny TEXT,
        created_at TEXT,
        UNIQUE(discovery_id))""")
    conn.commit()



def _register_relations(conn, rels: list) -> int:
    """v133：卡片抽取的关系落 relation 表（proposed 待审，7 日同 from+to+type 去重）。"""
    if not rels:
        return 0
    from . import relations_m as _rm
    from datetime import datetime, timedelta, timezone
    _rm.ensure_relation_table(conn)
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    n = 0
    for r in rels[:3]:
        if not isinstance(r, dict):
            continue
        frm, to, typ = str(r.get("from", "")).strip(), str(r.get("to", "")).strip(), str(r.get("type", "")).strip()
        if not (frm and to and typ):
            continue
        if conn.execute("SELECT 1 FROM relation WHERE from_symbol=? AND to_symbol=?"
                        " AND relation_type=? AND created_at >= ?",
                        (frm, to, typ, since)).fetchone():
            continue
        _rm.propose_relation(conn, frm, typ, to, product=str(r.get("product", ""))[:80],
                             confidence=str(r.get("confidence", ""))[:20], actor="event_card")
        n += 1
    return n


def pending_items(conn: sqlite3.Connection, limit: int) -> list:
    """待解读：分诊建议深读 且 尚无卡。"""
    ensure_table(conn)
    return conn.execute(
        "SELECT d.discovery_id, d.title, d.route_id, d.triage, d.retrieved_at"
        " FROM discovery_item d"
        " WHERE json_extract(d.triage,'$.deep_read_recommendation') = 1"
        " AND NOT EXISTS (SELECT 1 FROM event_card e WHERE e.discovery_id = d.discovery_id)"
        # v139：24h 同标题已被消费过（已有卡）→ 不再出卡——二手转载不重复解读
        " AND NOT EXISTS (SELECT 1 FROM event_card e2"
        " JOIN discovery_item d2 ON d2.discovery_id = e2.discovery_id"
        " WHERE d2.title = d.title"
        " AND e2.created_at >= datetime('now','-1 day'))"
        " ORDER BY d.retrieved_at DESC LIMIT ?", (limit,)).fetchall()




def _title_sim(a: str, b: str) -> float:
    """v197：跨源同事件检测——字符 bigram Jaccard。同源转载标题通常 0.6+，
    不同事件一般 <0.2；阈值 0.45 为研究配置（据 suppressed 审计迭代）。"""
    A = {a[i:i + 2] for i in range(max(0, len(a) - 1))} or {a}
    B = {b[i:i + 2] for i in range(max(0, len(b) - 1))} or {b}
    u = len(A | B)
    return len(A & B) / u if u else 0.0

def _prompt(item) -> str:
    tri = {}
    try:
        tri = json.loads(item["triage"] or "{}")
    except ValueError:
        pass
    return (
        "你是市场解读员。对这条快讯输出结构化解读 JSON：\n"
        f"快讯：{item['title']}\n"
        f"分诊参考：importance={tri.get('importance')}, relevance={tri.get('relevance')}\n"
        "字段：theme(主题) / what(发生了什么，带主体与数字，禁空泛) / why(为什么重要，"
        "影响链：谁受益谁承压) / watch(接下来盯什么) / entities(实体数组) / "
        "affected_symbols(提及的A股代码数组，可空)。"
    )


def interpret(conn: sqlite3.Connection, analyzer, item, now_iso: str) -> Optional[str]:
    ensure_table(conn)
    try:
        result = analyzer.analyze("event_card", _prompt(item), CARD_SCHEMA)
    except Exception as exc:
        audit(conn, "event_card_failed", actor="event_cards",
              detail={"discovery_id": item["discovery_id"], "error": str(exc)[:160]})
        return None
    if not getattr(result, "ok", False):
        audit(conn, "event_card_not_ok", actor="event_cards",
              detail={"discovery_id": item["discovery_id"],
                      "error": str(getattr(result, "error", "") or "")[:160]})
        return None
    out = result.structured or {}
    try:
        tri = json.loads(item["triage"] or "{}")
    except ValueError:
        tri = {}
    # v197：跨源同事件去重——近 24h 已有卡的源标题与新条目做 bigram Jaccard，
    # >=0.45 判同事件的不同源转述，跳过+审计（Anthropic 双卡实案：v139 精确标题
    # 匹配抓不到"标题不同但同事件"）
    _recent = conn.execute(
        "SELECT d.title FROM event_card e"
        " JOIN discovery_item d ON d.discovery_id = e.discovery_id"
        " WHERE e.created_at >= datetime('now','-1 day')").fetchall()
    # 阈值 0.45 为研究配置（源转载对 0.77 / LLM 标题对 0.38 / 无关 0.00 的校准留档）
    _dup = next((t for (t,) in _recent
                 if _title_sim(t or "", item["title"] or "") >= 0.45), None)
    if _dup is not None:
        audit(conn, "event_card_duplicate_suppressed", actor="event_cards",
              detail={"discovery_id": item["discovery_id"],
                      "title": (item["title"] or "")[:80],
                      "matched_title": (_dup or "")[:80]})
        return None
    wake = wake_decision(tri.get("actionability"))
    cid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO event_card(card_id, discovery_id, symbol, theme, what, why, watch,"
        " entities_json, affected_symbols_json, relations_json, importance, actionability, wake_status,"
        " model_env, cost_cny, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (cid, item["discovery_id"], None, str(out.get("theme", ""))[:80],
         str(out.get("what", "")), str(out.get("why", "")), str(out.get("watch", "")),
         json.dumps(out.get("entities") or [], ensure_ascii=False),
         json.dumps(out.get("affected_symbols") or [], ensure_ascii=False),
         json.dumps(out.get("relations") or [], ensure_ascii=False),
         tri.get("importance"), tri.get("actionability"), wake,
         getattr(result, "model_env", None),
         str(getattr(result, "cost_cny", "") or ""), _to_utc(now_iso)))
    _register_relations(conn, out.get("relations") or [])
    conn.commit()
    if wake != "archive":
        audit(conn, "event_card_wake", actor="event_cards",
              detail={"card_id": cid, "discovery_id": item["discovery_id"],
                      "actionability": tri.get("actionability"), "rule": "deterministic_§5.7"})
    return cid


def wake_decision(actionability: Optional[str]) -> str:
    """确定性唤醒判定（拍板：规则判定，LLM 无权唤醒）。"""
    if actionability in ("trader_review", "position_risk"):
        return "wake_logged"
    return "archive"


def sweep(conn: sqlite3.Connection, analyzer, budget: Optional[int] = None,
          now_iso: str = "") -> dict:
    """每槽预算内解读最旧未读条目（按 importance 优先）。"""
    ensure_table(conn)
    budget = budget if budget is not None else int(
        os.environ.get("MA_CARD_BUDGET_PER_SLOT", "3"))
    items = pending_items(conn, budget * 4)
    made = 0
    for it in items:
        if made >= budget:
            break
        if interpret(conn, analyzer, it, now_iso):
            made += 1
    return {"budget": budget, "cards": made, "pending_seen": len(items)}
