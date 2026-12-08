"""盘前整合（v122，§88-B 前半）：8:30 一次 cheap 调用产出全天共享的情报 digest。

digest = 近 20h 解读卡按 theme 聚类 → top 候选池匹配 affected_symbols →
LLM 归并 ≤8 主题（summary 必须含主体+数字，watch 具体）→ 落 premarket_digest。
9:00 深研按 digest_for(symbol) 精确查表消费——一次成本摊薄 20 只候选，
且 cutoff 在盘前（自然吃进隔夜美股/政策），正是 spec §4.5/§5.7 的显式化。"""
import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

from .db import audit

DIGEST_SCHEMA = {
    "type": "object", "required": ["themes"],
    "properties": {"themes": {"type": "array", "items": {
        "type": "object",
        "required": ["theme", "summary", "watch"],
        "properties": {
            "theme": {"type": "string"},
            "affected_symbols": {"type": "array", "items": {"type": "string"}},
            "summary": {"type": "string"},
            "watch": {"type": "array", "items": {"type": "string"}},
        }}}}}

_TZ8 = timezone(timedelta(hours=8))


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS premarket_digest(
        day TEXT PRIMARY KEY, cutoff_at TEXT, themes_json TEXT,
        created_at TEXT, model_env TEXT)""")
    conn.commit()


def build_digest(conn: sqlite3.Connection, analyzer, day: str = None,
                 force: bool = False) -> dict:
    """8:30 盘前整合。幂等：当日已有 digest 且非 force → 跳过。"""
    ensure_tables(conn)
    now = datetime.now(_TZ8)
    if day is None:
        day = now.strftime("%Y-%m-%d")
    if not force and conn.execute(
            "SELECT 1 FROM premarket_digest WHERE day=?", (day,)).fetchone():
        return {"skipped": "exists", "day": day}
    since = (now - timedelta(hours=20)).strftime("%Y-%m-%dT%H:%M:%S")
    themes = conn.execute(
        "SELECT theme, COUNT(*) n FROM event_card WHERE created_at >= ?"
        " GROUP BY theme ORDER BY n DESC LIMIT 12", (since,)).fetchall()
    if not themes:
        return {"skipped": "no_cards", "day": day}
    from . import matcher as _mt
    cands = conn.execute(
        "SELECT symbol FROM candidate_list WHERE list_date=?"
        " AND source IN ('nightly_screen','intel_signal','issue_watch')"
        " ORDER BY rank LIMIT 50",
        (day,)).fetchall()
    cand_terms = [(r["symbol"], _mt.symbol_terms(conn, r["symbol"])) for r in cands]
    theme_payload = []
    for t in themes:
        cards = conn.execute(
            "SELECT d.title, e.what FROM event_card e"
            " JOIN discovery_item d ON d.discovery_id = e.discovery_id"
            " WHERE e.theme=? AND e.created_at >= ? ORDER BY e.created_at"
            " DESC LIMIT 20", (t["theme"], since)).fetchall()
        text = " ".join((c["title"] or "") + " " + (c["what"] or "") for c in cards)
        affected = [sym for sym, terms in cand_terms if _mt.match(text, terms)]
        body = "\n".join(f"- {(c['title'] or '')[:80]}：{(c['what'] or '')[:80]}"
                          for c in cards[:12])
        theme_payload.append({"theme": t["theme"], "n": t["n"],
                            "affected": affected, "body": body})
    prompt = (
        "你是盘前情报整合员。把以下热点 theme 归并为 ≤8 个主题（可合并同质的），"
        "输出 JSON {themes:[{theme, affected_symbols, summary, watch}]}。"
        "纪律：summary ≤80 字必须含主体+数字+事件名，禁止空泛；"
        "watch 给 1-3 条具体的明日盯梢点；affected_symbols 从我给的候选池里选，"
        "没有就直接空数组；不编造实时数据。\n主题素材：\n"
        + "\n".join(f"■ {p['theme']}（热度{p['n']}，候选命中{p['affected']}）\n{p['body']}"
                     for p in theme_payload))
    try:
        result = analyzer.analyze("premarket_digest", prompt, DIGEST_SCHEMA)
    except Exception as exc:
        audit(conn, "premarket_digest_failed", actor="premarket",
              detail={"error": str(exc)[:160], "day": day})
        return {"failed": 1, "day": day}
    if not getattr(result, "ok", False):
        audit(conn, "premarket_digest_not_ok", actor="premarket",
              detail={"day": day})
        return {"failed": 1, "day": day}
    themes_out = (result.structured or {}).get("themes") or []
    cutoff = now.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    conn.execute(
        "INSERT OR REPLACE INTO premarket_digest(day, cutoff_at, themes_json,"
        " created_at, model_env) VALUES(?,?,?,?,?)",
        (day, cutoff, json.dumps(themes_out, ensure_ascii=False),
         datetime.now(timezone.utc).isoformat(),
         os.environ.get("CHEAP_WORKER_MODEL", "")))
    conn.commit()
    audit(conn, "premarket_digest", actor="premarket",
          detail={"day": day, "themes": len(themes_out), "cutoff": cutoff})
    return {"themes": len(themes_out), "day": day, "cutoff": cutoff}


def digest_for(conn: sqlite3.Connection, symbol: str, day: str = None) -> list:
    """9:00 深研消费：当日 digest 中 affected_symbols 命中该标的的主题行。"""
    if day is None:
        day = datetime.now(_TZ8).strftime("%Y-%m-%d")
    row = conn.execute(
        "SELECT themes_json FROM premarket_digest WHERE day=?", (day,)).fetchone()
    if not row:
        return []
    try:
        themes = json.loads(row[0] or "[]")
    except ValueError:
        return []
    out = []
    for t in themes:
        syms = t.get("affected_symbols") or []
        if not syms or symbol in syms:
            out.append(t)
    return out
