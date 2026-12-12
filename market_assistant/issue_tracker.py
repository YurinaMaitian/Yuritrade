"""议题跟踪（v111：模块自 topic_watch 更名为 issue_tracker——
旧 topic_watch 为投顾议题模块（同名冲突修复）；表 tracked_issue 等保持。
议题跟踪（v96-MVP 骨架，2026-12-08；v117a 立项三通道，2026-12-08）：跨日事件树。

自动立项（v117a 门槛修正）：单卡 critical 在生产环境永不出现（确定性分诊
上限 high，v96 门槛为死代码）——改三门槛任一命中即立项：①importance=critical
②actionability=position_risk ③同一 theme 当日≥2 张卡（热度聚合信号）。
theme+周桶去重不变；触发原因落审计（E8 校准分数据）。人工立项：create_issue()
（情报Tab/API 入口，actor 记立项人）；节点推进/证据链/滚动摘要=v117b，
结案调度+校准回流+前端交互=v117c。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone, timedelta

from .db import audit

TZ8 = timezone(timedelta(hours=8))

# 通用节点模板（预写；具体议题可在后续版本覆盖）
NODE_TEMPLATES = [
    ("官方回应", "当事人/监管/公司官方声明或公告"),
    ("后续披露", "订单/合作/业绩等实质进展披露"),
    ("市场反应", "板块/个股放量异动确认"),
    ("监管动作", "问询函/停牌核查/风险提示"),
]


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS tracked_issue(
        issue_id TEXT PRIMARY KEY, title TEXT, symbol TEXT,
        status TEXT DEFAULT 'monitoring',   -- monitoring | escalated | closed
        source_card_id TEXT, week_bucket TEXT,
        created_at TEXT, closed_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS issue_node(
        node_id TEXT PRIMARY KEY, issue_id TEXT, definition TEXT, required_tier TEXT,
        achieved_at TEXT, evidence_json TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS issue_evidence(
        evidence_id TEXT PRIMARY KEY, issue_id TEXT, card_id TEXT,
        discovery_id TEXT, node_name TEXT, added_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS issue_summary(
        issue_id TEXT, version INTEGER, content TEXT, what_changed TEXT,
        evidence_up_to TEXT, created_at TEXT, PRIMARY KEY(issue_id, version))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS issue_calibration(
        issue_id TEXT PRIMARY KEY, origin TEXT, outcome TEXT, calibration TEXT,
        opened_at TEXT, closed_at TEXT, nodes_total INTEGER,
        nodes_achieved INTEGER, hit_rate REAL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS issue_ref(
        ref_id TEXT PRIMARY KEY, issue_id TEXT, summary_version INTEGER,
        consumer TEXT, consumer_ref TEXT, node_states TEXT, created_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS issue_signal(
        id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id TEXT, signal_json TEXT, created_at TEXT)""")
    conn.commit()


def _week_bucket(day: str) -> str:
    y, m, d = int(day[:4]), int(day[5:7]), int(day[8:10])
    iso = datetime(y, m, d).isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def auto_create(conn: sqlite3.Connection, day: str = None) -> dict:
    """自动立项（v117a）：当日解读卡按 theme 聚合，三门槛任一命中即立项。

    ①importance='critical' ②actionability='position_risk'
    ③同一 theme 当日≥2 张卡（聚合热度信号——单卡 critical 在生产不存在，
    确定性分诊只到 high）。theme+周桶去重；trigger 原因落审计。"""
    ensure_tables(conn)
    if day is None:
        day = datetime.now(TZ8).strftime("%Y-%m-%d")
    try:
        rows = conn.execute(
            "SELECT card_id, theme, importance, actionability FROM event_card"
            " WHERE created_at LIKE ?", (day + "%",)).fetchall()
    except sqlite3.Error:
        return {"created": 0, "reason": "no_event_card"}
    theme_count: dict = {}
    for r in rows:
        t = (r["theme"] or "").strip()[:60]
        theme_count[t] = theme_count.get(t, 0) + 1
    created = 0
    triggered: set = set()
    for r in rows:
        title = (r["theme"] or "").strip()[:60] or "未命名议题"
        why = None
        if r["importance"] == "critical":
            why = "critical"
        elif r["actionability"] == "position_risk":
            why = "position_risk"
        elif theme_count.get(title, 0) >= 2:
            why = "theme_repeat"
        if not why or title in triggered:
            continue
        triggered.add(title)
        bucket = _week_bucket(day)
        key = hashlib.sha1(f"{title}|{bucket}".encode()).hexdigest()[:16]
        if conn.execute("SELECT 1 FROM tracked_issue WHERE issue_id=?",
                        (f"auto_{key}",)).fetchone():
            continue
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO tracked_issue(issue_id, title, symbol, status, source_card_id,"
            " week_bucket, created_at) VALUES(?,?,?,?,?,?,?)",
            (f"auto_{key}", title, None, "monitoring", r["card_id"], bucket, now))
        for name, desc in NODE_TEMPLATES:
            conn.execute(
                "INSERT INTO issue_node(node_id, issue_id, definition, required_tier)"
                " VALUES(?,?,?,?)",
                (f"auto_{key}:{name}", f"auto_{key}", f"{name}：{desc}", "official_or_tier1"))
        conn.commit()
        created += 1
        audit(conn, "tracked_issue_created", actor="issue_tracker",
              detail={"issue_id": f"auto_{key}", "title": title,
                      "card_id": r["card_id"], "trigger": why})
    return {"created": created, "scanned": len(rows)}


def create_issue(conn: sqlite3.Connection, title: str, actor: str = "user",
                 seed_card_id: str = None, symbol: str = None) -> str:
    """人工立项（v117a）：情报 Tab"➕立项"按钮 / POST /api/assistant/issues。

    E8 校准分口径：actor=立项人（user=人工立项，与 auto 对立）；
    seed_card_id 记首条证据来源。节点推进与证据链表在 v117b。"""
    ensure_tables(conn)
    title = (title or "").strip()[:60]
    if not title:
        raise ValueError("title 必填")
    iid = f"manual_{uuid.uuid4().hex[:12]}"
    day = datetime.now(TZ8).strftime("%Y-%m-%d")
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT INTO tracked_issue(issue_id, title, symbol, status, source_card_id,"
        " week_bucket, created_at) VALUES(?,?,?,?,?,?,?)",
        (iid, title, symbol, "monitoring", seed_card_id, _week_bucket(day), now))
    for name, desc in NODE_TEMPLATES:
        conn.execute(
            "INSERT INTO issue_node(node_id, issue_id, definition, required_tier)"
            " VALUES(?,?,?,?)",
            (f"{iid}:{name}", iid, f"{name}：{desc}", "official_or_tier1"))
    conn.commit()
    audit(conn, "tracked_issue_created", actor=actor or "user",
          detail={"issue_id": iid, "title": title, "origin": "manual",
                  "seed_card_id": seed_card_id})
    return iid



# v117b：节点确定性核对关键词集（definition 仍给人看，关键词给机器看；
# 新增节点类型时同步维护；keyword_sets 化=v117 批判第 2 条的落地）
NODE_KEYWORDS = {
    "官方回应": ["回应", "澄清", "声明", "回复", "辟谣", "公告"],
    "后续披露": ["披露", "确认", "发布", "通报"],
    "市场反应": ["涨停", "跌停", "异动", "拉升", "跳水", "大涨", "大跌",
              "放量", "飙升", "封板"],
    "监管动作": ["监管", "问询", "处罚", "立案", "警示函", "调查"],
}


def _advance_cursor(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute(
            "SELECT value_json FROM system_metric WHERE name='issue_advance_cursor'"
        ).fetchone()
        return (row[0] if row else "") or ""
    except sqlite3.Error:
        return ""


def match_open_issues(conn: sqlite3.Connection, text: str) -> list:
    """卡文本 → 开放议题（v117b 标题子串；v118 增 symbol 通道：议题挂标的时按
    instrument 词表匹配）。matcher 统一心脏，别名扩展在 matcher 内。"""
    from . import matcher as _mt
    out = []
    for r in conn.execute(
            "SELECT issue_id, title, symbol FROM tracked_issue"
            " WHERE status='monitoring'"):
        t = (r["title"] or "")[:12]
        if t and t in text:
            out.append({"issue_id": r["issue_id"], "title": r["title"]})
            continue
        if r["symbol"]:
            if _mt.match(text, _mt.symbol_terms(conn, r["symbol"])):
                out.append({"issue_id": r["issue_id"], "title": r["title"]})
    return out


def advance(conn: sqlite3.Connection) -> dict:
    """节点推进（v117b）：扫描水位之后的 new 解读卡——
    命中开放议题 → issue_evidence 去重入队 + 逐节点关键词核对
    （命中未达成节点 → achieved_at + evidence_json）。水位存 system_metric，
    重启续扫、卡不重复处理。只做确定性核对，零 LLM。"""
    ensure_tables(conn)
    cursor = _advance_cursor(conn)
    rows = conn.execute(
        "SELECT e.card_id, e.discovery_id, e.theme, e.what,"
        " d.title AS dtitle FROM event_card e"
        " LEFT JOIN discovery_item d ON d.discovery_id = e.discovery_id"
        " WHERE e.created_at > ? ORDER BY e.created_at", (cursor,)).fetchall()
    linked = nodes_hit = 0
    now = datetime.now(timezone.utc).isoformat()
    max_ts = cursor
    for r in rows:
        text = f"{r['theme'] or ''} {r['dtitle'] or ''} {r['what'] or ''}"
        for iss in match_open_issues(conn, text):
            linked += 1
            node_name = None
            for n in conn.execute(
                    "SELECT node_id, definition, achieved_at FROM issue_node"
                    " WHERE issue_id=?", (iss["issue_id"],)):
                nm = (n["definition"] or "").split("：")[0]
                hits = [kw for kw in NODE_KEYWORDS.get(nm, []) if kw in text]
                if hits and not n["achieved_at"]:
                    conn.execute(
                        "UPDATE issue_node SET achieved_at=?, evidence_json=?"
                        " WHERE node_id=?",
                        (now, json.dumps({"card_id": r["card_id"], "hits": hits},
                                        ensure_ascii=False), n["node_id"]))
                    nodes_hit += 1
                    node_name = node_name or nm
            conn.execute(
                "INSERT OR IGNORE INTO issue_evidence"
                "(evidence_id, issue_id, card_id, discovery_id, node_name, added_at)"
                " VALUES(?,?,?,?,?,?)",
                (f"{iss['issue_id']}:{r['card_id']}", iss["issue_id"],
                 r["card_id"], r["discovery_id"], node_name, now))
        ts = conn.execute(
            "SELECT created_at FROM event_card WHERE card_id=?",
            (r["card_id"],)).fetchone()
        if ts and ts[0] > max_ts:
            max_ts = ts[0]
    if rows:
        conn.execute(
            "INSERT OR REPLACE INTO system_metric(name, at, value_json)"
            " VALUES('issue_advance_cursor', ?, ?)", (now, max_ts))
        conn.commit()
        audit(conn, "issue_advance", actor="issue_tracker",
              detail={"scanned": len(rows), "linked": linked, "nodes_hit": nodes_hit})
    return {"scanned": len(rows), "linked": linked, "nodes_hit": nodes_hit}


SUMMARY_SCHEMA = {
    "type": "object", "required": ["summary", "what_changed"],
    "properties": {"summary": {"type": "string"}, "what_changed": {"type": "string"}},
}


def _node_states(conn: sqlite3.Connection, issue_id: str) -> str:
    parts = []
    for n in conn.execute(
            "SELECT definition, achieved_at FROM issue_node WHERE issue_id=?",
            (issue_id,)):
        nm = (n["definition"] or "").split("：")[0]
        parts.append(f"{nm}{'✓' + (n['achieved_at'] or '')[:16] if n['achieved_at'] else '○'}")
    return " ".join(parts)


def _evidence_rows(conn: sqlite3.Connection, issue_id: str, since: str) -> list:
    return conn.execute(
        "SELECT ie.added_at, ie.node_name, ec.theme, ec.what, di.title"
        " FROM issue_evidence ie"
        " LEFT JOIN event_card ec ON ec.card_id = ie.card_id"
        " LEFT JOIN discovery_item di ON di.discovery_id = ie.discovery_id"
        " WHERE ie.issue_id=? AND ie.added_at > ? ORDER BY ie.added_at",
        (issue_id, since or "")).fetchall()


def _summarize(conn: sqlite3.Connection, analyzer, issue_id: str, title: str,
               old_summary: str, version_no: int, ev_rows: list) -> dict:
    """合成一版新摘要（shared by refresh/rebuild）。纪律：只合并新证据，不改写既有事实。"""
    ev_txt = "\n".join(
        f"- [{(r['added_at'] or '')[:16]}] {r['title'] or r['theme'] or ''}："
        f"{(r['what'] or '')[:60]}{'（节点：' + r['node_name'] + '）' if r['node_name'] else ''}"
        for r in ev_rows) or "（无证据文本）"
    prompt = (
        f"你是议题跟踪员。议题：{title}\n"
        f"节点状态：{_node_states(conn, issue_id)}\n"
        f"旧摘要 v{version_no}：{old_summary or '（首版，无旧摘要）'}\n"
        f"{'新增' if version_no else ''}证据：\n{ev_txt}\n"
        "任务：合并证据生成 JSON {summary, what_changed}。纪律：只许合并新证据，"
        "不得改写旧摘要既有事实；summary ≤200 字；what_changed ≤80 字说清增量；"
        "无法核实的内容不要写进 summary。")
    result = analyzer.analyze("issue_summary", prompt, SUMMARY_SCHEMA)
    if not getattr(result, "ok", False):
        raise RuntimeError("analyzer not ok")
    st = result.structured or {}
    return {"summary": st.get("summary") or "", "what_changed": st.get("what_changed") or ""}


def refresh_summaries(conn: sqlite3.Connection, analyzer,
                      budget: int = 10) -> dict:
    """滚动摘要批量刷新（v117c-1）：对有新证据的开放议题逐只刷新一次。

    版本链 issue_summary 只增不改（防漂移+可审计）；evidence_up_to 水位幂等；
    失败留审计、水位不动、下次重试。默认 21:00 槽日刷一次。"""
    ensure_tables(conn)
    refreshed = skipped = failed = 0
    for iss in conn.execute(
            "SELECT issue_id, title FROM tracked_issue WHERE status='monitoring'"
            ).fetchall():
        if refreshed >= budget:
            break
        upto = conn.execute(
            "SELECT MAX(added_at) m FROM issue_evidence WHERE issue_id=?",
            (iss["issue_id"],)).fetchone()["m"]
        if not upto:
            skipped += 1
            continue
        last = conn.execute(
            "SELECT version, content, evidence_up_to FROM issue_summary"
            " WHERE issue_id=? ORDER BY version DESC LIMIT 1",
            (iss["issue_id"],)).fetchone()
        if last and (last["evidence_up_to"] or "") >= upto:
            skipped += 1
            continue
        ev_rows = _evidence_rows(conn, iss["issue_id"],
                                 last["evidence_up_to"] if last else "")
        try:
            out = _summarize(conn, analyzer, iss["issue_id"], iss["title"],
                             last["content"] if last else "",
                             last["version"] if last else 0, ev_rows)
        except Exception as exc:
            audit(conn, "issue_summary_failed", actor="issue_tracker",
                  detail={"issue_id": iss["issue_id"], "error": str(exc)[:160]})
            failed += 1
            continue
        conn.execute(
            "INSERT INTO issue_summary(issue_id, version, content, what_changed,"
            " evidence_up_to, created_at) VALUES(?,?,?,?,?,?)",
            (iss["issue_id"], (last["version"] if last else 0) + 1,
             out["summary"], out["what_changed"], upto,
             datetime.now(timezone.utc).isoformat()))
        conn.commit()
        refreshed += 1
    return {"refreshed": refreshed, "skipped": skipped, "failed": failed}


def rebuild_summary(conn: sqlite3.Connection, analyzer, issue_id: str) -> dict:
    """全量重建（防漂移兜底）：拿该议题全部证据从头生成一版，what_changed 标重建。

    攒多轮怀疑漂移时用；正常路径走 refresh_summaries 增量。"""
    ensure_tables(conn)
    iss = conn.execute("SELECT title FROM tracked_issue WHERE issue_id=?",
                       (issue_id,)).fetchone()
    if not iss:
        raise ValueError("issue 不存在")
    rows = _evidence_rows(conn, issue_id, "")
    last = conn.execute(
        "SELECT version FROM issue_summary WHERE issue_id=?"
        " ORDER BY version DESC LIMIT 1", (issue_id,)).fetchone()
    out = _summarize(conn, analyzer, issue_id, iss["title"], "", 0, rows)
    upto = conn.execute("SELECT MAX(added_at) m FROM issue_evidence WHERE issue_id=?",
                        (issue_id,)).fetchone()["m"] or ""
    conn.execute(
        "INSERT INTO issue_summary(issue_id, version, content, what_changed,"
        " evidence_up_to, created_at) VALUES(?,?,?,?,?,?)",
        (issue_id, (last["version"] if last else 0) + 1, out["summary"],
         "（全量重建）", upto, datetime.now(timezone.utc).isoformat()))
    conn.commit()
    audit(conn, "issue_summary_rebuild", actor="issue_tracker",
          detail={"issue_id": issue_id, "evidence_n": len(rows)})
    return {"version": (last["version"] if last else 0) + 1, "evidence_n": len(rows)}


def _finalize(conn: sqlite3.Connection, issue_id: str, title: str,
              created_at: str, outcome: str, calibration: str,
              nodes_total: int, nodes_achieved: int) -> None:
    """结案落库：状态+closed_at+审计+E8 校准行（幂等 INSERT OR REPLACE）。"""
    now_iso = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE tracked_issue SET status=?, closed_at=? WHERE issue_id=?",
        (outcome, now_iso, issue_id))
    audit(conn, "tracked_issue_closed", actor="issue_tracker",
          detail={"issue_id": issue_id, "title": title, "outcome": outcome,
                  "calibration": calibration})
    conn.execute(
        "INSERT OR REPLACE INTO issue_calibration(issue_id, origin, outcome,"
        " calibration, opened_at, closed_at, nodes_total, nodes_achieved,"
        " hit_rate) VALUES(?,?,?,?,?,?,?,?,?)",
        (issue_id, "auto" if issue_id.startswith("auto_") else "manual",
         outcome, calibration, created_at, now_iso, nodes_total,
         nodes_achieved,
         round(nodes_achieved / nodes_total, 4) if nodes_total else None))



def latest_summary(conn: sqlite3.Connection, issue_id: str):
    return conn.execute(
        "SELECT version, content, what_changed FROM issue_summary"
        " WHERE issue_id=? ORDER BY version DESC LIMIT 1",
        (issue_id,)).fetchone()


def related_issues(conn: sqlite3.Connection, symbol: str = None,
                   via_text: str = None) -> list:
    """候选 → 关联开放议题（v121）：symbol 精确通道 + 标题子串通道（via_text=
    情报摘要等文本）。消费方注入 prompt 前先查这里。"""
    out = []
    for r in conn.execute(
            "SELECT issue_id, title, symbol FROM tracked_issue"
            " WHERE status='monitoring'"):
        if symbol and r["symbol"] == symbol:
            out.append({"issue_id": r["issue_id"], "title": r["title"]})
            continue
        if via_text and (r["title"] or "")[:12] in via_text:
            out.append({"issue_id": r["issue_id"], "title": r["title"]})
    return out


def record_ref(conn: sqlite3.Connection, issue_id: str, summary_version,
               consumer: str, consumer_ref: str, node_states: str) -> None:
    """消费记录（v121）：谁（consumer）在什么上下文（consumer_ref）用了哪版
    议题摘要+当时节点状态。MEM-005 纪律的议题版——事后能回答"它当时看没看
    那条反转"。幂等：同一议题同一消费上下文只记一次。"""
    ensure_tables(conn)
    conn.execute(
        "INSERT OR IGNORE INTO issue_ref(ref_id, issue_id, summary_version,"
        " consumer, consumer_ref, node_states, created_at) VALUES(?,?,?,?,?,?,?)",
        (f"{issue_id}:{consumer}:{consumer_ref}", issue_id, summary_version,
         consumer, consumer_ref, node_states,
         datetime.now(timezone.utc).isoformat()))
    conn.commit()


def issue_ref_lines(conn: sqlite3.Connection, issue_id: str,
                    limit: int = 10) -> list:
    """议题卡消费记录视图数据（前端 v117c-3+ 渲染用）。"""
    return [dict(r) for r in conn.execute(
        "SELECT consumer, consumer_ref, summary_version, node_states, created_at"
        " FROM issue_ref WHERE issue_id=? ORDER BY created_at DESC LIMIT ?",
        (issue_id, limit)).fetchall()]

def close_check(conn: sqlite3.Connection, quiet_days: int = 5) -> dict:
    """结案调度（v117c-3）：随 21:00 摘要日刷跑。两档自动结案——
    resolved=全节点达成（剧本命中）；stale=≥quiet_days 无新证据（无证据按立项日）。
    落 issue_calibration（E8 人工/机器立项校准分数据源）。"""
    ensure_tables(conn)
    now = datetime.now(timezone.utc)
    out = {"resolved": 0, "stale": 0}
    for iss in conn.execute(
            "SELECT issue_id, title, created_at FROM tracked_issue"
            " WHERE status='monitoring'").fetchall():
        n = conn.execute(
            "SELECT COUNT(*) n, SUM(CASE WHEN achieved_at IS NOT NULL"
            " THEN 1 ELSE 0 END) a FROM issue_node WHERE issue_id=?",
            (iss["issue_id"],)).fetchone()
        total, ach = n["n"] or 0, n["a"] or 0
        last_ev = conn.execute(
            "SELECT MAX(added_at) m FROM issue_evidence WHERE issue_id=?",
            (iss["issue_id"],)).fetchone()["m"]
        base = last_ev or iss["created_at"]
        try:
            age = (now - datetime.fromisoformat(
                (base or "").replace("Z", "+00:00"))).days
        except ValueError:
            continue
        if total and ach == total:
            _finalize(conn, iss["issue_id"], iss["title"], iss["created_at"],
                      "resolved", "剧本命中", total, ach)
            out["resolved"] += 1
        elif age >= quiet_days:
            _finalize(conn, iss["issue_id"], iss["title"], iss["created_at"],
                      "stale", "不了了之", total, ach)
            out["stale"] += 1
    if out["resolved"] or out["stale"]:
        conn.commit()
    return out

def close_issue(conn: sqlite3.Connection, issue_id: str, verdict: str) -> None:
    """结案：记校准结论（verdict 自由文本），状态 closed。"""
    ensure_tables(conn)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute("UPDATE tracked_issue SET status='closed', closed_at=? WHERE issue_id=?",
                 (now, issue_id))
    conn.execute("INSERT INTO issue_signal(issue_id, signal_json, created_at) VALUES(?,?,?)",
                 (issue_id, json.dumps({"type": "close", "verdict": verdict[:300]}, ensure_ascii=False), now))
    conn.commit()
    audit(conn, "tracked_issue_closed", actor="topic_watch",
          detail={"issue_id": issue_id, "verdict": verdict[:120]})
