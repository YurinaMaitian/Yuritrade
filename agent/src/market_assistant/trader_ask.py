"""USER_QUERY 查账接口（v84，2026-12-07 拍板扩展唤醒源）。

用户在工作台直接提问（"为什么盘中买 600176"/"为什么选它进候选"/"巨石这公告怎么看"）→
确定性检索证据（提及标的的漏斗/订单/解读卡 + 最新简报，编号 E1..En）→ trader_fast
基于证据回答，引用编号；不知道就说不知道，不预测不推荐买卖。
全过程审计（user_query），记忆 as-of 原则照旧：只查历史与当前，不查未来。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Optional

from .db import audit

SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "uncertainties": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["answer"],
}


def _mentioned_symbols(conn: sqlite3.Connection, q: str) -> list:
    hits = []
    try:
        for r in conn.execute("SELECT symbol, code6, name FROM instrument"):
            code = r["code6"] or ""
            name = r["name"] or ""
            if (code and code in q) or (len(name) >= 2 and name in q):
                hits.append(r["symbol"])
            if len(hits) >= 5:
                break
    except sqlite3.Error:
        pass
    if any(k in q for k in ("持仓", "持有", "买了", "仓位")):
        try:
            for r in conn.execute("SELECT DISTINCT symbol FROM paper_order LIMIT 10"):
                if r["symbol"] not in hits:
                    hits.append(r["symbol"])
        except sqlite3.Error:
            pass
    return hits[:5]


def _gather(conn: sqlite3.Connection, symbols: list) -> list:
    ev: list = []
    for sym in symbols:
        code6 = sym.split(".")[0]
        try:
            f = conn.execute(
                "SELECT strategy_id, stage, count FROM strategy_funnel_daily"
                " WHERE symbol=? AND day=date('now','+8 hours')", (sym,)).fetchall()
            if f:
                ev.append(f"{sym} 今日漏斗：" + " ".join(
                    f"{r['strategy_id']}/{r['stage']}={r['count']}" for r in f))
        except sqlite3.Error:
            pass
        try:
            for r in conn.execute(
                    "SELECT side, quantity, limit_price, status FROM paper_order"
                    " WHERE symbol=? ORDER BY created_at DESC LIMIT 3", (sym,)):
                ev.append(f"{sym} 订单：{r['side']} {r['quantity']} @ {r['limit_price']} ({r['status']})")
        except sqlite3.Error:
            pass
        try:
            for r in conn.execute(
                    "SELECT e.theme, substr(e.what,1,80) FROM event_card e"
                    " JOIN discovery_item d ON d.discovery_id=e.discovery_id"
                    " WHERE d.title LIKE ? ORDER BY e.created_at DESC LIMIT 2", (f"%{code6}%",)):
                ev.append(f"{sym} 解读卡：{r[0]}——{r[1]}")
        except sqlite3.Error:
            pass
    try:
        b = conn.execute(
            "SELECT title, substr(body,1,200) FROM notification WHERE title LIKE '简报%'"
            " ORDER BY created_at DESC LIMIT 1").fetchone()
        if b:
            ev.append(f"最新简报《{b[0]}》：{b[1]}")
    except sqlite3.Error:
        pass
    return ev[:12]


def ask(conn: sqlite3.Connection, analyzer, question: str, now_iso: Optional[str] = None) -> dict:
    question = (question or "").strip()
    if not question:
        return {"error": "empty_question"}
    # v107 经验吸收：经验性陈述双用途——既回答也登记为可校准假设
    from . import experience as _exp
    absorbed = None
    if _exp.is_experience(question):
        absorbed = _exp.absorb(conn, analyzer, question, as_of=now_iso or "")
    symbols = _mentioned_symbols(conn, question)
    evidence = _gather(conn, symbols)
    # v124：关联议题证据（查账也能看到跨日上下文）+ 消费记录落 issue_ref
    from . import issue_tracker as _it
    issue_lines: list = []
    for sym in symbols:
        for ri in _it.related_issues(conn, symbol=sym, via_text=question):
            summ = _it.latest_summary(conn, ri["issue_id"])
            states = _it._node_states(conn, ri["issue_id"])
            v_no = summ["version"] if summ else None
            body = (summ["content"][:120] if summ else "（尚无摘要）")
            line = (f"议题《{ri['title']}》（节点：{states}）"
                    f"摘要 v{v_no}：{body}")
            if line not in issue_lines:
                issue_lines.append(line)
            _it.record_ref(conn, ri["issue_id"], v_no, "user_query",
                           f"ask:{question[:40]}", states)
    evidence = evidence + issue_lines
    lines = "\n".join(f"E{i+1}. {e}" for i, e in enumerate(evidence)) or "（未检索到相关证据）"
    prompt = (
        "你是 Trader 的查账接口。用户提问：\"" + question[:300] + "\"\n"
        "可用证据（编号引用）：\n" + lines + "\n"
        "要求：只基于证据回答，引用 E 编号；证据不足就明确说不知道/未记录；"
        "解释行为与原因，不预测市场、不推荐买卖；涉及时效性内容注明 as_of。")
    try:
        result = analyzer.analyze("trader_ask", prompt, SCHEMA)
    except Exception as exc:
        audit(conn, "user_query_failed", actor="trader_ask", detail={"q": question[:120], "error": str(exc)[:160]})
        return {"error": "llm_failed"}
    if not getattr(result, "ok", False):
        audit(conn, "user_query_not_ok", actor="trader_ask",
              detail={"q": question[:120], "error": str(getattr(result, "error", "") or "")[:160]})
        return {"error": "llm_not_ok"}
    out = result.structured or {}
    audit(conn, "user_query", actor="trader_ask",
          detail={"q": question[:160], "symbols": symbols, "evidence_n": len(evidence)})
    answer = str(out.get("answer", ""))
    if absorbed:
        answer += (f"\n\n〔已登记假设 {absorbed['hypothesis_id']}〕{absorbed['claim']}"
                   f"（把握 {absorbed['confidence']}，{absorbed['resolve_by']} 前验证——"
                   f"到期判定后计 Brier 校准分）")
    return {"answer": answer, "evidence": evidence, "symbols": symbols,
            "uncertainties": out.get("uncertainties") or [],
            "absorbed": absorbed}
