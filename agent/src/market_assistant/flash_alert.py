"""FLASH_ALERT（v165 / v6 §17B）：重大快讯确定性直推——不等 LLM、不等简报。

设计要点（2026-12-10 与用户对齐，注释写死防后人加方向词）：
- 只回答"要不要马上让人看到"，不回答利好/利空。方向归 RAPID_CONTEXT（LLM）
  与 market_confirmation（量价），量价为最终裁判；确定性层不做极性判断。
- 事件类型是封闭集合（监管/披露词汇十年不变），不存在"利好利空词表求全"问题。
- 加急通道是双保险之一：漏匹配的消息仍走常规 分诊→解读卡→简报 链，不丢失。
- 每消息留痕 flash_trace（v6 §17B.4 九段审计从本表开始攒；v1 先记 decision 段）。
- 词表变更必须 +1 FLASH_RULES_VERSION 并用金丝雀事件回放验证（FLS-018）。
"""
from __future__ import annotations

import json
import sqlite3
import uuid

from .db import audit, utcnow
from .notifications.outbox import enqueue

FLASH_RULES_VERSION = "flash_rules_v2"

CORRECTION_WORDS = ["更正", "撤回", "澄清"]
RISK_WORDS = ["立案", "被立案", "调查", "处罚", "警示函", "违规", "退市",
              "停牌", "风险提示", "减持", "冻结", "诉讼", "仲裁", "破产", "违约",
              "ST"]
EVENT_WORDS = ["中标", "合同", "订单", "获批", "量产", "投产", "签约",
               "涨价", "停产", "召回"]

TRACE_DDL = """CREATE TABLE IF NOT EXISTS flash_trace(
  trace_id     TEXT PRIMARY KEY,
  discovery_id TEXT,
  rule_version TEXT,
  decision     TEXT,
  reason_code  TEXT,
  symbols      TEXT,
  priority     TEXT,
  notif_id     TEXT,
  created_at   TEXT
)"""


def ensure_trace_table(conn: sqlite3.Connection) -> None:
    conn.execute(TRACE_DDL)
    conn.commit()


def _get_cursor(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value_json FROM system_metric"
                       " WHERE name='flash_alert_cursor' AND at='default'").fetchone()
    try:
        return json.loads(row[0]).get("first_seen_at", "") if row else ""
    except Exception:
        return ""


def _set_cursor(conn: sqlite3.Connection, val: str) -> None:
    conn.execute("INSERT OR REPLACE INTO system_metric(name, at, value_json)"
                 " VALUES('flash_alert_cursor','default',?)",
                 (json.dumps({"first_seen_at": val}, ensure_ascii=False),))
    conn.commit()


def _holdings(conn: sqlite3.Connection) -> dict:
    """模拟持仓 + 真实已确认持仓 → {symbol: {paper: n, real_sellable: n|None}}"""
    out: dict = {}
    try:
        for sym, qty in conn.execute(
                "SELECT symbol, SUM(quantity) FROM position_lot GROUP BY symbol"):
            if qty:
                out.setdefault(sym, {})["paper"] = int(qty)
    except sqlite3.Error:
        pass
    try:
        from . import real_account as _ra
        _ra.ensure_trade_table(conn)
        _ra._ensure_col_superseded(conn)
        rows = conn.execute(
            "SELECT symbol, side, quantity, traded_date FROM real_trade"
            " WHERE confirmed_at IS NOT NULL AND superseded_by IS NULL").fetchall()
        net: dict = {}
        today_buy: dict = {}
        today = utcnow()[:10]
        for sym, side, qty, td in rows:
            q = int(qty)
            net[sym] = net.get(sym, 0) + (q if side == "buy" else -q)
            if side == "buy" and td == today:
                today_buy[sym] = today_buy.get(sym, 0) + q
        for sym, n in net.items():
            if n > 0:
                out.setdefault(sym, {})["real_sellable"] = max(0, n - today_buy.get(sym, 0))
    except sqlite3.Error:
        pass
    return out


def _candidates(conn: sqlite3.Connection) -> set:
    row = conn.execute("SELECT MAX(list_date) FROM candidate_list").fetchone()
    if not row or not row[0]:
        return set()
    return {r[0] for r in conn.execute(
        "SELECT symbol FROM candidate_list WHERE list_date=?", (row[0],))}


def _entities(conn, title, coverage_flags, pool):
    """命中实体：cls stock_list（v163 白送）+ matcher 子串（对 pool 内标的，零 LLM）。"""
    hits, seen = [], set()
    try:
        data = json.loads(coverage_flags or "{}")
        for code6 in (data.get("stock_list") or []):
            r = conn.execute("SELECT symbol FROM instrument WHERE code6=?",
                             (str(code6),)).fetchone()
            if r and r[0] not in seen:
                hits.append(r[0])
                seen.add(r[0])
    except Exception:
        pass
    if len(hits) < 5:
        from . import matcher
        for sym in pool:
            if sym in seen:
                continue
            if matcher.match(title or "", matcher.symbol_terms(conn, sym)):
                hits.append(sym)
                seen.add(sym)
            if len(hits) >= 5:
                break
    return hits


def evaluate(conn, title, raw, holdings, cands):
    """单条决策（无 LLM、无方向判断）。规则含义见模块 docstring。"""
    pool = list(holdings) + [s for s in cands if s not in holdings]
    ents = _entities(conn, title, raw, pool)
    held = [s for s in ents if s in holdings]
    t = title or ""
    corr = any(w in t for w in CORRECTION_WORDS)
    risk = any(w in t for w in RISK_WORDS)
    event = any(w in t for w in EVENT_WORDS)
    if corr and ents:
        # v168：更正类需实体指名才 P0（评论标题"无惧澄清XX4连板"误触实案）；
        # 无实体命中说明是评论/板块叙事，降级 P1 观察
        return {"decision": "p0", "reason": "correction_overturns",
                "symbols": ents, "held": held}
    if corr:
        return {"decision": "p1", "reason": "correction_no_entity",
                "symbols": ents, "held": held}
    if risk and held:
        return {"decision": "p0", "reason": "risk_named_holding",
                "symbols": ents, "held": held}
    if held:
        return {"decision": "p1", "reason": "holding_named_neutral",
                "symbols": ents, "held": held}
    c_hit = [s for s in ents if s in cands]
    if c_hit and (risk or event):
        return {"decision": "p1", "reason": "candidate_event",
                "symbols": ents, "held": []}
    return {"decision": "archive_only",
            "reason": "no_rule_match" if not ents else "entity_no_pool_interest",
            "symbols": ents, "held": []}


def _render(title, first_seen_at, source_name, ev, holdings):
    lvl = "P0" if ev["decision"] == "p0" else "P1"
    lines = [f"【快讯直推|{lvl}】{title}"]
    lines.append(f"来源:{source_name}|发现:{first_seen_at}"
                 f"|规则:{ev['reason']}({FLASH_RULES_VERSION})")
    if ev["held"]:
        desc = []
        for s in ev["held"]:
            st = holdings.get(s, {})
            seg = s
            if st.get("paper"):
                seg += f" 模拟{st['paper']}股"
            if st.get("real_sellable") is not None:
                seg += f" 真实可卖{st['real_sellable']}股(T+1已扣)"
            desc.append(seg)
        lines.append("持仓关联:" + ";".join(desc))
    lines.append("待解读|方向未判断,量价确认为准")
    return "\n".join(lines)


def _bigrams(s: str) -> set:
    import re as _re
    s = _re.sub(r"\s+", "", s or "")
    return {s[k:k + 2] for k in range(len(s) - 1)} or ({s} if s else set())


def _title_similar(a: str, b: str, thr: float = 0.6) -> bool:
    """v222 跨源同题判定：标题 bigram Jaccard ≥ thr。芯源微双源实案（财联社+东财
    间隔 4 分钟各推一次，LLM 跟着烧双份）。"""
    A, B = _bigrams(a), _bigrams(b)
    if not A or not B:
        return False
    return len(A & B) / len(A | B) >= thr


def _today_pushed_titles(conn) -> list:
    """当日已直推的快讯标题（去前缀后的消息体第一行）。"""
    from .db import utcnow
    day = utcnow()[:10]
    rows = conn.execute(
        "SELECT body FROM notification"
        " WHERE channel='qq:strategy' AND title LIKE '[快讯直推|%'"
        " AND substr(created_at,1,10)=?"
        " ORDER BY created_at DESC LIMIT 80", (day,)).fetchall()
    out = []
    for r in rows:
        body = str(r[0] or "")
        first = body.split("\n", 1)[0].strip()
        if first:
            out.append(first)
    return out


def scan(conn, limit=100):
    """扫增量（水位线 cursor）→ 逐条 evaluate → 入队+留痕 → 推进水位。"""
    ensure_trace_table(conn)
    cursor = _get_cursor(conn)
    if not cursor:
        # v166：首扫游标初始化到"现在"——否则会把库里几千条历史快讯逐批重评，
        # 翻出几天前的"更正"当新警报推送（14:40 生产实案：evaluated=100/分钟恒定=积压排空）
        cursor = utcnow()
        _set_cursor(conn, cursor)
        audit(conn, "flash_cursor_init", actor="flash_alert",
              detail={"first_seen_at": cursor})
        return {"evaluated": 0, "p0": 0, "p1": 0, "archive_only": 0,
                "note": "cursor_initialized_to_now"}
    rows = conn.execute(
        "SELECT discovery_id, title, coverage_flags, first_seen_at FROM discovery_item"
        " WHERE first_seen_at > ? ORDER BY first_seen_at LIMIT ?", (cursor, limit)).fetchall()
    holdings = _holdings(conn)
    cands = _candidates(conn)
    counts = {"evaluated": 0, "p0": 0, "p1": 0, "archive_only": 0}
    last_ts = cursor
    # v171：跨源同题去重（v57 只做了 cls 内部；财联社+东财同题各推一次的 15:39/15:43 实案）。
    # 标题前 15 字（去数字标点）归组，同组只评 first_seen_at 最新的一条（FLS-011）；
    # 其余记 trace duplicate_suppressed，不影响后续 event 归并线程
    import re as _re
    groups = {}
    for did, title, cov, fsa in rows:
        key = _re.sub(r"[0-9\\s\\p{P}]", "", (title or ""))[:15]
        if not key:
            key = did
        if key not in groups or (fsa or "") > (groups[key][3] or ""):
            groups[key] = (did, title, cov, fsa)
    seen_dids = {v[0] for v in groups.values()}
    for did, title, cov, fsa in rows:
        if did not in seen_dids:
            conn.execute("INSERT OR REPLACE INTO flash_trace"
                         "(trace_id, discovery_id, rule_version, decision, reason_code,"
                         " symbols, priority, notif_id, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                         (str(__import__("uuid").uuid4()), did, FLASH_RULES_VERSION,
                          "duplicate_suppressed", "cross_source_dup",
                          "[]", None, None, utcnow()))
            conn.commit()
            continue
        ev = evaluate(conn, title, cov, holdings, cands)
        counts["evaluated"] += 1
        last_ts = max(last_ts, fsa or "")
        notif_id = None
        if ev["decision"] != "archive_only":
            try:
                src = json.loads(cov or "{}").get("source_name", "l2_flash")
            except Exception:
                src = "l2_flash"
            body = _render(title or "", fsa or "", src, ev, holdings)
            # v222 跨源同题去重：与当日已推标题 bigram Jaccard ≥0.6 → 抑制+审计
            _plain = (title or "").strip()
            if any(_title_similar(_plain, p) for p in _today_pushed_titles(conn)):
                counts["duplicate"] = counts.get("duplicate", 0) + 1
                audit(conn, "flash_duplicate_suppressed", actor="flash_alert",
                      detail={"title": _plain[:120], "source": src})
                conn.commit()
                continue
            # v167：Dispatcher 按 channel 精确匹配 sender（outbox.py senders.get(r["channel"])；
            # "qq" 无 sender → 冻结 pending 永不投递（14:50 生产实案，三条 P0 全部 deferred）。
            # 路由规则与 v15 双群一致：P0/P1 必达 → qq:strategy；简报/运维类才走 qq:ops
            notif_id = enqueue(
                conn, "qq:strategy",
                f"[快讯直推|{'P0' if ev['decision'] == 'p0' else 'P1'}] {title or ''}"[:80],
                body, f"flash:{did}", priority=ev["decision"])
            counts[ev["decision"]] += 1
            # v211 RAPID_CONTEXT：直推入队成功后登记异步补充解读（不等 LLM）
            if notif_id:
                from . import rapid_context as _rc
                _rc.queue_for(conn, did, notif_id, title or "")
        else:
            counts["archive_only"] += 1
        conn.execute("INSERT OR REPLACE INTO flash_trace"
                     "(trace_id, discovery_id, rule_version, decision, reason_code,"
                     " symbols, priority, notif_id, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                     (str(uuid.uuid4()), did, FLASH_RULES_VERSION, ev["decision"],
                      ev["reason"], json.dumps(ev["symbols"], ensure_ascii=False),
                      ev["decision"], notif_id, utcnow()))
        conn.commit()
    if rows:
        _set_cursor(conn, last_ts)
        audit(conn, "flash_scan", actor="flash_alert",
              detail={**counts, "rule_version": FLASH_RULES_VERSION, "cursor": last_ts})
    return counts
