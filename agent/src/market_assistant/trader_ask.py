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
            if (code and code in q) or (len(name) >= 2 and name in q) \
                or (len(name) >= 4 and name[2:] in q):   # v131：去前缀简称（巨石→中国巨石）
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




RELATION_SCHEMA = {
    "type": "object", "required": ["from_symbol", "relation_type", "to_symbol"],
    "properties": {
        "from_symbol": {"type": "string"}, "relation_type": {"type": "string"},
        "to_symbol": {"type": "string"}, "product": {"type": "string"},
        "confidence": {"type": "string"},
    }}


def _is_relation_register(q: str) -> bool:
    return q.strip().startswith(("登记关系", "记录关系", "添加关系"))



def _is_relation_review(q: str):
    """v135：对话即审核——"待审关系"列表 / "审核通过 rel_xxx" / "审核拒绝 rel_xxx"。返回 (mode, rid)。"""
    s = q.strip()
    if s.startswith("待审关系") or s == "待审":
        return ("list", None)
    for verb, mode in (("审核通过", "approve"), ("批准", "approve"),
                       ("审核拒绝", "reject"), ("驳回", "reject")):
        if s.startswith(verb):
            rid = s[len(verb):].strip().split()[0] if len(s) > len(verb) else ""
            return (mode, rid)
    return (None, None)


def _is_scenario_question(q: str) -> bool:
    """走势类问题识别（v131）：问走向/预测/操作征询——进剧本模式而非查账模式。"""
    kws = ("怎么走", "接下来", "会怎样", "预测", "怎么看", "怎么办",
           "会涨", "会跌", "反弹", "抄底", "买入怎么样", "卖出怎么样", "该不该")
    return any(k in q for k in kws)


def _recent_user_questions(conn: sqlite3.Connection, limit: int = 3) -> list:
    """v131 短期记忆：最近几条问 Trader 的问题（脉络注入，不重复交代背景）。"""
    try:
        return [r["detail_json"] for r in conn.execute(
            "SELECT detail_json FROM audit_log WHERE action='user_query'"
            " ORDER BY at DESC LIMIT ?", (limit,)).fetchall()][::-1]
    except sqlite3.Error:
        return []


def _scenario_inputs(conn: sqlite3.Connection, symbol: str) -> str:
    """剧本素材（确定性组装）：技术摘要+最新bar/量比+持仓成本+近24h卡片+议题状态。"""
    from . import nightly_screen as _ns
    parts = [f"技术摘要：{_ns._tech_summary(conn, symbol)}"]
    try:
        row = conn.execute(
            "SELECT close, volume, bar_end_ts FROM minute_bar WHERE symbol=?"
            " AND is_final=1 ORDER BY bar_end_ts DESC LIMIT 1", (symbol,)).fetchone()
        if row:
            parts.append(f"最新bar：{row['bar_end_ts'][:16]} 收{row['close']} 量{row['volume']}")
    except sqlite3.Error:
        pass
    try:
        r = conn.execute(
            "SELECT quantity, cost_price FROM real_position_lot WHERE symbol=?"
            " AND available>0 LIMIT 1", (symbol,)).fetchone()
        if r:
            parts.append(f"你的持仓：{r['quantity']}股 成本{r['cost_price']}")
    except sqlite3.Error:
        pass
    try:
        cards = conn.execute(
            "SELECT theme FROM event_card WHERE created_at >= datetime('now','-1 day')"
            " AND (theme LIKE ? OR ?) LIMIT 3",
            (f"%{symbol[:6]}%", f"%{symbol}%",)).fetchall()
        if cards:
            parts.append("相关快讯主题：" + "；".join(c["theme"] or "" for c in cards))
    except sqlite3.Error:
        pass
    rl = _rm_relations_line(conn, symbol)
    if rl:
        parts.append(rl)
    try:
        from . import issue_tracker as _it
        rel = _it.related_issues(conn, symbol=symbol)
        for ri in rel[:1]:
            parts.append(f"关联议题：《{ri['title']}》节点：{_it._node_states(conn, ri['issue_id'])}")
    except Exception:
        pass
    return "\n".join(parts)


SCENARIO_SCHEMA = {
    "type": "object", "required": ["scenarios", "disclaimer"],
    "properties": {
        "scenarios": {"type": "array", "items": {
            "type": "object",
            "required": ["name", "premise", "confirmation", "invalidation", "stance", "position_note"],
            "properties": {
                "name": {"type": "string"}, "premise": {"type": "string"},
                "confirmation": {"type": "string"}, "invalidation": {"type": "string"},
                "stance": {"type": "string"},          # 条件满足度：最接近/需防/基准
                "position_note": {"type": "string"},  # 对你持仓的含义
            }}, "maxItems": 3},
        "disclaimer": {"type": "string"},
    }}





def _rm_relations_line(conn: sqlite3.Connection, symbol: str) -> str:
    from . import relations_m as _rm
    try:
        return _rm.relations_line(conn, symbol)
    except Exception:
        return ""


def _env_line(conn: sqlite3.Connection, symbol: str) -> str:
    """v132 环境行（确定性）：指数今日涨跌/量比 + 个股20日 vs 指数20日相对强弱 +
    所属板块（instrument.sector）。指数 symbol 需在 instrument（code6 如 399006）。"""
    def _idx_summary(sym_code: str) -> dict:
        try:
            rows = conn.execute(
                "SELECT substr(bar_end_ts,1,10) d, close, volume FROM minute_bar"
                " WHERE symbol=? AND is_final=1 ORDER BY bar_end_ts DESC LIMIT 40",
                (sym_code,)).fetchall()
        except sqlite3.Error:
            return {}
        by_day: dict = {}
        for r in rows:
            by_day.setdefault(r["d"], {"close": float(r["close"]), "vol": int(r["volume"] or 0)})
        days = sorted(by_day)
        if len(days) < 2:
            return {}
        last, prev = by_day[days[-1]], by_day[days[-2]]
        return {"chg": (last["close"] / prev["close"] - 1) * 100 if prev["close"] else 0.0,
                "close": last["close"], "vol": last["vol"]}
    def _ret20(sym: str) -> float:
        try:
            rows = conn.execute(
                "SELECT DISTINCT substr(bar_end_ts,1,10) d, close FROM minute_bar"
                " WHERE symbol=? AND is_final=1 ORDER BY bar_end_ts DESC LIMIT 21",
                (sym,)).fetchall()
        except sqlite3.Error:
            return 0.0
        by_day = {}
        for r in rows:
            by_day.setdefault(r["d"], float(r["close"]))
        cs = [by_day[d] for d in sorted(by_day)]
        if len(cs) < 6 or not cs[-21 if len(cs) >= 21 else 0]:
            return 0.0
        base_c = cs[-21] if len(cs) >= 21 else cs[0]
        return (cs[-1] / base_c - 1) * 100 if base_c else 0.0
    env = []
    idx = _idx_summary("399006.SZ") or _idx_summary("399006")
    if idx:
        env.append(f"创业板指 今日{idx['chg']:+.1f}%")
    cyb_ret = _ret20("399006.SZ") or _ret20("399006")
    stk_ret = _ret20(symbol)
    if cyb_ret and stk_ret:
        env.append(f"20日相对创业板 {stk_ret - cyb_ret:+.1f}%")
    try:
        r = conn.execute("SELECT sector FROM instrument WHERE symbol=?", (symbol,)).fetchone()
        if r and r["sector"]:
            env.append(f"所属板块：{r['sector']}")
    except sqlite3.Error:
        pass
    return "环境：" + "｜".join(env) if env else ""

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
    # v135：对话即审核（关系 proposed→active/rejected，零前端）
    from . import relations_m as _rm
    _rm.ensure_relation_table(conn)
    _mode, _rid = _is_relation_review(question)
    if _mode == "list":
        pend = _rm.list_pending(conn)
        items = [f"{p['relation_id']}: {p['from_symbol']} -[{p['relation_type']}]-> "
                 f"{p['to_symbol']}{':' + p['product'] if p['product'] else ''}"
                 f"（{p['created_by']}）" for p in pend]
        audit(conn, "user_query", actor="trader_ask",
              detail={"question": question[:400], "mode": "relation_list"})
        return {"answer": "待审关系：\n" + ("\n".join(items) if items else "（空）"),
                "evidence": []}
    if _mode in ("approve", "reject") and _rid:
        ok = _rm.set_status(conn, _rid, "active" if _mode == "approve" else "rejected",
                            actor="user")
        audit(conn, "user_query", actor="trader_ask",
              detail={"question": question[:400], "mode": f"relation_{_mode}",
                      "rid": _rid, "result": ok})
        if ok:
            verb = "通过" if _mode == "approve" else "拒绝"
            tail = "现在会进入剧本素材" if _mode == "approve" else "已留档不删"
            return {"answer": f"{_rid} 已{verb}，{tail}。", "evidence": []}
        return {"answer": f"{_rid} 不在待审状态（可能已审过或 id 有误）。", "evidence": []}
    # v136：对话确认成交（pending_confirmation → confirmed，前端入口未做前的过渡）
    _cs = question.strip()
    if _cs.startswith("确认成交"):
        ref = _cs[len("确认成交"):].strip().split()[0] if len(_cs) > 4 else ""
        try:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(real_trade_report)")]
            if "client_report_id" in cols and "status" in cols and ref:
                cur = conn.execute(
                    "UPDATE real_trade_report SET status='confirmed'"
                    " WHERE client_report_id=? AND status='pending_confirmation'", (ref,))
                conn.commit()
                ok = cur.rowcount > 0
            else:
                ok = False
        except sqlite3.Error as exc:
            return {"answer": f"确认失败（表结构或状态字段异常）：{exc}", "evidence": []}
        audit(conn, "user_query", actor="trader_ask",
              detail={"question": question[:400], "mode": "confirm_fill",
                      "ref": ref, "result": ok})
        if ok:
            return {"answer": f"{ref} 已确认入账，真实持仓与可卖数量已更新。", "evidence": []}
        return {"answer": f"{ref} 不在待确认状态（已确认过或编号有误）。", "evidence": []}
    # v132：对话登记关系通道（"登记关系：生益科技的上游是电子布供应商XXX"）
    from . import relations_m as _rm
    if _is_relation_register(question):
        try:
            result = analyzer.analyze("relation_register",
                                      question[:400] + "\n提取 from_symbol/relation_type"
                                      "(upstream|downstream|supplier|customer|competitor|peer)/"
                                      "to_symbol/product/confidence，输出 JSON。", RELATION_SCHEMA)
            st = result.structured or {}
            rid = _rm.propose_relation(
                conn, st.get("from_symbol", ""), st.get("relation_type", ""),
                st.get("to_symbol", ""), st.get("product", ""),
                st.get("confidence", ""), actor="user")
            answer = (f"已登记关系 rel：{st.get('from_symbol')} -[{st.get('relation_type')}]-> "
                      f"{st.get('to_symbol')}（proposed 待审，id={rid}）")
        except Exception as exc:
            answer = f"登记失败：{exc}"
        audit(conn, "user_query", actor="trader_ask",
              detail={"question": question[:400], "mode": "relation_register"})
        return {"answer": answer, "evidence": []}
    # v124：关联议题证据（查账也能看到跨日上下文）+ 消费记录落 issue_ref
    from . import issue_tracker as _it
    _it.ensure_tables(conn)   # v131：老库/裸库无议题表——幂等建表不炸查账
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
    # v131：走势类问题 → 剧本模式（条件剧本，非预言）
    scenario = _is_scenario_question(question) and bool(symbols)
    recent = _recent_user_questions(conn)
    if scenario:
        material = "\n".join(_scenario_inputs(conn, s) for s in symbols[:2])
        envs = [e for e in (_env_line(conn, s) for s in symbols[:2]) if e]
        if envs:
            material += "\n" + "\n".join(envs)
        prompt = (
            "你是 Trader 的情景分析接口。用户提问：\"" + question[:300] + "\"\n"
            + material + "\n"
            + (("近期你问过：" + " | ".join(recent) + "\n") if recent else "")
            + "可用证据（编号引用）：\n" + lines + "\n"
            "任务：输出 2-3 个条件剧本，按条件满足度排序（最接近/需防/基准）："
            "每个剧本含 premise（前提与已满足程度）、confirmation（确认信号）、"
            "invalidation（失效条件）、stance（排序理由）、position_note（对持仓的含义）。"
            "纪律：禁止单点预测与目标价预言；每剧本必须可证伪；"
            "disclaimer 固定写明：剧本非预测、未校准、非交易指令。")
        schema = SCENARIO_SCHEMA
        purpose = "trader_ask_scenario"
    else:
        prompt = (
            "你是用户的投顾助手（盘账与讨论接口），语气专业直接、像合作多年的交易搭子。"
            "可以讨论失效条件、风险框架与策略依据；仍不预测市场走势、不推荐具体买卖动作。"
            "用户提问：\"" + question[:300] + "\"\n"
            "可用证据（编号引用）：\n" + lines + "\n"
            "要求：只基于证据回答，引用 E 编号；证据不足就明确说不知道/未记录；"
            "解释行为与原因，不预测市场、不推荐买卖；涉及时效性内容注明 as_of。")
        schema = SCHEMA
        purpose = "trader_ask"
    try:
        result = analyzer.analyze(purpose, prompt, schema)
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
    if scenario:
        parts = []
        for i, sc in enumerate(out.get("scenarios") or [], start=1):
            parts.append(
                f"剧本{'ABC'[i-1] if i <= 3 else i}〔{sc.get('stance', '')}〕"
                f"{sc.get('name', '')}\n  前提：{sc.get('premise', '')}\n"
                f"  确认：{sc.get('confirmation', '')}\n  失效：{sc.get('invalidation', '')}\n"
                f"  持仓含义：{sc.get('position_note', '')}")
        parts.append(str(out.get("disclaimer", "")))
        answer = "\n\n".join(parts)
    else:
        answer = str(out.get("answer", ""))
    if absorbed:
        answer += (f"\n\n〔已登记假设 {absorbed['hypothesis_id']}〕{absorbed['claim']}"
                   f"（把握 {absorbed['confidence']}，{absorbed['resolve_by']} 前验证——"
                   f"到期判定后计 Brier 校准分）")
    return {"answer": answer, "evidence": evidence, "symbols": symbols,
            "uncertainties": out.get("uncertainties") or [],
            "absorbed": absorbed}
