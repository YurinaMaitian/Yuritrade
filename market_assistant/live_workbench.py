"""实时工作台数据层（v38）：统计、模拟盘总览、便利贴、文件/简报、级联重置。"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from typing import Optional


# ---------------------------------------------------------------------------
# 统计：token / 唤醒 / 行动
# ---------------------------------------------------------------------------

def usage_stats(conn: sqlite3.Connection) -> dict:
    today = _now()[:10]
    row_all = conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(CAST(cost_cny AS REAL)),0) AS cost,"
        " COALESCE(SUM(tokens_in),0) AS tin, COALESCE(SUM(tokens_out),0) AS tout"
        " FROM llm_analysis_run").fetchone()
    row_today = conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(CAST(cost_cny AS REAL)),0) AS cost,"
        " COALESCE(SUM(tokens_in),0) AS tin, COALESCE(SUM(tokens_out),0) AS tout"
        " FROM llm_analysis_run WHERE substr(created_at,1,10)=?", (today,)).fetchone()
    wakes = conn.execute("SELECT COUNT(*) FROM market_wake_event").fetchone()[0]
    wakes_today = conn.execute(
        "SELECT COUNT(*) FROM market_wake_event WHERE substr(created_at,1,10)=?",
        (today,)).fetchone()[0]
    actions = conn.execute("SELECT COUNT(*) FROM decision_validity").fetchone()[0]
    actions_today = conn.execute(
        "SELECT COUNT(*) FROM decision_validity WHERE substr(created_at,1,10)=?",
        (today,)).fetchone()[0]
    return {
        "today": {"calls": row_today["n"], "cost": round(row_today["cost"], 4),
                  "tokens_in": row_today["tin"], "tokens_out": row_today["tout"],
                  "wakes": wakes_today, "actions": actions_today},
        "total": {"calls": row_all["n"], "cost": round(row_all["cost"], 4),
                  "tokens_in": row_all["tin"], "tokens_out": row_all["tout"],
                  "wakes": wakes, "actions": actions},
    }


# ---------------------------------------------------------------------------
# 模拟盘总览：NAV 曲线 / 持仓 / 成交
# ---------------------------------------------------------------------------

def paper_overview(conn: sqlite3.Connection,
                   account_id: Optional[str] = None) -> dict:
    acc = account_id or "advisor_portfolio"
    nav_rows = conn.execute(
        "SELECT at, nav, cash FROM nav_snapshot WHERE account_id=?"
        " ORDER BY at", (acc,)).fetchall()
    lots = conn.execute(
        "SELECT symbol, quantity, cost_price, acquired_date FROM position_lot"
        " WHERE account_id=? AND quantity>0", (acc,)).fetchall()
    fills = conn.execute(
        "SELECT fill_id, order_id, symbol, side, quantity, price, amount,"
        " fee, source_ts, created_at FROM paper_fill"
        " WHERE account_id=? ORDER BY created_at DESC LIMIT 50", (acc,)).fetchall()
    acc_row = conn.execute(
        "SELECT cash, initial_cash FROM paper_account WHERE account_id=?",
        (acc,)).fetchone()
    return {
        "account_id": acc,
        "nav_curve": [{"day": r["at"], "nav": r["nav"], "cash": r["cash"]}
                      for r in nav_rows],
        "positions": [dict(r) for r in lots],
        "recent_fills": [dict(r) for r in fills],
        "cash": acc_row["cash"] if acc_row else None,
        "initial_cash": acc_row["initial_cash"] if acc_row else None,
    }


# ---------------------------------------------------------------------------
# 决策便利贴：ACTIVE 论点卡 + 置顶便签
# ---------------------------------------------------------------------------

def sticky_board(conn: sqlite3.Connection) -> dict:
    theses = conn.execute(
        "SELECT t.thesis_id, t.symbol, t.playbook_id, t.thesis_statement,"
        " t.invalidation_json, t.hypothetical_view, t.as_of,"
        " v.decision_id, v.valid_until, v.status"
        " FROM ex_ante_thesis t JOIN decision_validity v"
        " ON v.decision_id = t.decision_id"
        " WHERE v.status = 'ACTIVE' ORDER BY t.created_at DESC LIMIT 20").fetchall()
    notes = conn.execute(
        "SELECT note_id, content, source, created_at FROM user_note"
        " WHERE pinned = 1 ORDER BY created_at DESC LIMIT 10").fetchall()
    plans = conn.execute(
        "SELECT plan_id, plan_date, plan_note FROM premarket_plan"
        " ORDER BY created_at DESC LIMIT 3").fetchall()
    return {
        "theses": [dict(r) for r in theses],
        "pinned_notes": [dict(r) for r in notes],
        "premarket": [dict(r) for r in plans],
    }


def add_note(conn: sqlite3.Connection, content: str,
             pinned: bool = True, source: str = "user") -> str:
    from .reviews import save_user_note
    nid = save_user_note(conn, _now()[:10], content, source=source)
    if pinned:
        conn.execute("UPDATE user_note SET pinned=1 WHERE note_id=?", (nid,))
        conn.commit()
    return nid


def unpin_note(conn: sqlite3.Connection, note_id: str) -> None:
    conn.execute("UPDATE user_note SET pinned=0 WHERE note_id=?", (note_id,))
    conn.commit()


# ---------------------------------------------------------------------------
# 文件浏览 + 简报
# ---------------------------------------------------------------------------

def files_list(conn: sqlite3.Connection, limit: int = 20) -> list:
    rows = conn.execute(
        "SELECT doc_id, source_id, source_url, title, published_at, fetched_at,"
        " sha256 FROM official_document ORDER BY fetched_at DESC LIMIT ?",
        (limit,)).fetchall()
    return [dict(r) for r in rows]


def audit_trail(conn: sqlite3.Connection, limit: int = 30) -> list:
    """审计 Tab：最近审计动作时间线（as_of 转 +08）。"""
    rows = conn.execute(
        "SELECT at, actor, action, detail_json FROM audit_log"
        " ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
    return [{"at": _cst(r["at"]), "actor": r["actor"], "action": r["action"],
             "detail": (r["detail_json"] or "")[:140]} for r in rows]


def hypotheses_feed(conn: sqlite3.Connection, limit: int = 10) -> list:
    """假设区：经验陈述登记册（claim/confidence/到期/Brier）。"""
    try:
        conn.execute("SELECT 1 FROM folk_hypothesis LIMIT 1").fetchone()
    except sqlite3.Error:
        return []
    rows = conn.execute(
        "SELECT h.hypothesis_id, h.title, h.statement, h.created_at,"
        " f.forecast_id, f.claim, f.confidence, f.resolve_by, f.outcome, f.brier"
        " FROM folk_hypothesis h LEFT JOIN folk_forecast f ON f.hypothesis_id=h.hypothesis_id"
        " ORDER BY h.created_at DESC LIMIT ?", (limit,)).fetchall()
    return [{**dict(r), "created_at": _cst(r["created_at"])} for r in rows]


def tracked_issues(conn: sqlite3.Connection, limit: int = 10) -> list:
    """议题区（v117c-2 四层卡数据）：头部=最新滚动摘要+版本号/节点轨/证据队列。"""
    try:
        conn.execute("SELECT 1 FROM tracked_issue LIMIT 1").fetchone()
    except sqlite3.Error:
        return []
    issues = conn.execute(
        "SELECT issue_id, title, status, week_bucket, created_at FROM tracked_issue"
        " ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for it in issues:
        nodes = conn.execute(
            "SELECT definition, achieved_at, evidence_json FROM issue_node"
            " WHERE issue_id=?", (it["issue_id"],)).fetchall()
        summ = conn.execute(
            "SELECT version, content, what_changed, evidence_up_to FROM issue_summary"
            " WHERE issue_id=? ORDER BY version DESC LIMIT 1",
            (it["issue_id"],)).fetchone()
        versions_n = conn.execute(
            "SELECT COUNT(*) n FROM issue_summary WHERE issue_id=?",
            (it["issue_id"],)).fetchone()["n"]
        ev_rows = conn.execute(
            "SELECT ie.added_at, ie.node_name, di.title, di.discovery_id"
            " FROM issue_evidence ie"
            " LEFT JOIN discovery_item di ON di.discovery_id = ie.discovery_id"
            " WHERE ie.issue_id=? ORDER BY ie.added_at DESC LIMIT 20",
            (it["issue_id"],)).fetchall()
        cal = conn.execute(
            "SELECT outcome, calibration, hit_rate FROM issue_calibration"
            " WHERE issue_id=?", (it["issue_id"],)).fetchone()
        out.append({**dict(it), "created_at": _cst(it["created_at"]),
                    "nodes": [{"definition": n["definition"], "done": bool(n["achieved_at"])}
                              for n in nodes],
                    "summary": ({"version": summ["version"], "content": summ["content"],
                                 "what_changed": summ["what_changed"]}
                                if summ else None),
                    "summary_versions": versions_n,
                    "evidence": [{"added_at": _cst(e["added_at"]),
                                  "node_name": e["node_name"], "title": e["title"]}
                                 for e in ev_rows],
                    "calibration": (dict(cal) if cal else None)})
    return out


def event_signals(conn: sqlite3.Connection, limit: int = 15) -> list:
    """情报 Tab"信号"区：event_signal 待处理碰撞（消息×候选）。"""
    try:
        conn.execute("SELECT 1 FROM event_signal LIMIT 1").fetchone()
    except sqlite3.Error:
        return []
    rows = conn.execute(
        "SELECT signal_id, day, symbol, title, importance, candidate_rank, status"
        " FROM event_signal ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def recent_cards(conn: sqlite3.Connection, limit: int = 20) -> list:
    """首页"重要事件及证据"区块数据源：解读卡 + 源快讯标题，时间转 +08:00。"""
    from . import event_cards as _ec
    _ec.ensure_table(conn)
    rows = conn.execute(
        "SELECT e.card_id, e.theme, e.what, e.why, e.watch, e.importance,"
        " e.actionability, e.wake_status, e.created_at, d.title AS src_title"
        " FROM event_card e LEFT JOIN discovery_item d ON d.discovery_id = e.discovery_id"
        " ORDER BY e.created_at DESC LIMIT ?", (limit,)).fetchall()
    return [{**dict(r), "created_at": _cst(r["created_at"])} for r in rows]


def briefings(conn: sqlite3.Connection, limit: int = 20) -> list:
    rows = conn.execute(
        "SELECT notif_id, title, body, priority, status, created_at"
        " FROM notification ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    # v77：显示边界转 +08:00（此前 created_at 原样下发，面板显示 07:00=UTC 的误会来源）
    return [{**dict(r), "created_at": _cst(r["created_at"])} for r in rows]


# ---------------------------------------------------------------------------
# 级联重置（存档式，非提示词欺骗）
# ---------------------------------------------------------------------------

def reset_paper_account(conn: sqlite3.Connection, account_id: str,
                        reason: str, actor: str = "user",
                        initial_cash: Optional[str] = None) -> dict:
    """重置：旧账户封存 → ACTIVE 决策链级联收口 → position_revision+1 → 新账户。
    账户不存在时=开户初始化（首次点"重置"即建仓）。"""
    from .db import audit, utcnow
    old = conn.execute("SELECT * FROM paper_account WHERE account_id=?",
                       (account_id,)).fetchone()
    if old is None:
        # v46：首次重置=开户（初始化语义），不报错
        cash0 = str(initial_cash) if initial_cash else "100000"
        from .db import audit as _audit
        conn.execute("INSERT INTO paper_account(account_id, label, initial_cash,"
                     " cash, created_at) VALUES (?,?,?,?,?)",
                     (account_id, f"init:{account_id}", cash0, cash0, utcnow()))
        _audit(conn, "paper_account_created", actor=actor,
               detail={"account_id": account_id, "initial_cash": cash0,
                       "reason": reason[:200]})
        conn.commit()
        return {"archived_account": None, "chains_closed": 0,
                "new_revision": f"init-{cash0}"}
    ts = utcnow()
    archived_id = (f"archived:{account_id}:" + ts[:19].replace(chr(58), chr(45)) + "-" + uuid.uuid4().hex[:6])
    conn.execute("UPDATE paper_account SET account_id=? WHERE account_id=?",
                 (archived_id, account_id))
    n_close = 0
    for t in ("decision_validity",):
        cur = conn.execute(
            f"UPDATE {t} SET status='SUPERSEDED' WHERE status='ACTIVE'")
        n_close += cur.rowcount
    new_rev = f"rev-reset-{ts[:10]}"
    new_cash = str(initial_cash) if initial_cash else old["initial_cash"]
    audit(conn, "paper_account_reset", actor=actor,
          detail={"old_account": archived_id, "new_revision": new_rev,
                  "chains_closed": n_close, "reason": reason[:300],
                  "initial_cash": new_cash})
    conn.execute(
        "INSERT INTO paper_account(account_id, label, initial_cash, cash,"
        " created_at) VALUES (?,?,?,?,?)",
        (account_id, f"reset:{account_id}", new_cash, new_cash, ts))
    conn.commit()
    return {"archived_account": archived_id, "chains_closed": n_close,
            "new_revision": new_rev}




# ---------------------------------------------------------------------------
# 关注股（用户自定义，喂动态行情池）
# ---------------------------------------------------------------------------

def list_watch(conn: sqlite3.Connection) -> list:
    return [dict(r) for r in conn.execute(
        "SELECT symbol, note, created_at FROM user_watch ORDER BY created_at").fetchall()]


def add_watch(conn: sqlite3.Connection, symbol: str, note: str = "") -> None:
    """v205：入库前严格核验（名称→唯一解析为规范代码；失败拒绝+审计）。"""
    sym = symbol.strip().upper()
    if not sym:
        raise ValueError("symbol 必填")
    from .symbol_guard import resolve_symbol_strict
    resolved, err, cands = resolve_symbol_strict(conn, sym)
    if not resolved:
        from .db import audit
        audit(conn, "watch_rejected", actor="live_workbench",
              detail={"input": sym[:40], "reason": err,
                      "candidates": [list(c) for c in cands[:5]]})
        conn.commit()
        raise ValueError(f"标的无法核验：{err}")
    conn.execute("INSERT OR REPLACE INTO user_watch(symbol, note, created_at)"
                 " VALUES (?,?,?)", (resolved, note, _now()))
    conn.commit()



def remove_watch(conn: sqlite3.Connection, symbol: str) -> None:
    conn.execute("DELETE FROM user_watch WHERE symbol=?", (symbol.strip().upper(),))
    conn.commit()


# ---------------------------------------------------------------------------
# 复盘包 + Trader 心里话
# ---------------------------------------------------------------------------

def review_packages(conn: sqlite3.Connection, limit: int = 14) -> list:
    """每晚 postmarket_review 一行=一个复盘包（可导出 Markdown）。"""
    rows = conn.execute(
        "SELECT review_id, plan_date, next_day_plan, created_at FROM postmarket_review"
        " ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def export_review_markdown(conn: sqlite3.Connection, plan_date: str) -> str:
    from .reviews import export_review_package
    return export_review_package(conn, plan_date)


def trader_thoughts(conn: sqlite3.Connection, limit: int = 15) -> list:
    """心里话：最近 Trader 审议的原文理由（审计快照）。"""
    rows = conn.execute(
        "SELECT at, detail_json FROM audit_log"
        " WHERE action IN ('trader_periodic_veto','decision_flip_without_new_evidence')"
        " ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        try:
            d = json.loads(r["detail_json"])
        except Exception:
            continue
        entry = {"at": r["at"]}
        for k in ("symbol", "reason", "verdict", "detail"):
            if k in d:
                entry[k] = d[k]
        out.append(entry)
    return out

def advisor_candidates(conn: sqlite3.Connection, limit: int = 20) -> list:
    """它看好的：v90 起优先夜间筛选器成果（candidate_list + 深研触发条件），
    无新清单时回退 advisor_tiering（旧投顾分层，兼容只读）。"""
    try:
        day = conn.execute(
            "SELECT MAX(list_date) FROM candidate_list WHERE source IN"
                " ('nightly_screen','intel_signal','issue_watch')").fetchone()[0]
    except sqlite3.Error:
        day = None
    if day:
        out = []
        for r in conn.execute(
                "SELECT symbol, rank, note FROM candidate_list"
                " WHERE list_date=? AND source IN"
                " ('nightly_screen','intel_signal','issue_watch')"
                " ORDER BY rank LIMIT ?",
                (day, limit)):
            try:
                reasons = json.loads(r["note"] or "{}")
            except ValueError:
                reasons = {}
            deep = reasons.get("deep") or {}
            _tr = (deep.get("tomorrow_triggers") or [None])[0]
            # v128/v128.1：老脏数据里可能是对象（deepseek 的 {condition,meaning}/
            # {text}/{trigger,watch} 等形态）——键表与 nightly._norm_item 对齐，
            # 多键拼接，压成字符串防 React #31
            if isinstance(_tr, dict):
                _vals = [str(_tr[k]) for k in ("condition", "trigger", "text",
                                                "meaning", "watch", "title", "point")
                         if _tr.get(k)]
                trig = "；".join(_vals) if _vals else json.dumps(_tr, ensure_ascii=False)
            else:
                trig = _tr
            # v212 论据上屏（数据侧）：support/against 文本随 API 下发（§165 ③
            # 展示欠账——此前只有计数）；键表与 nightly._norm_item 对齐压成字符串
            def _norm_list(xs):
                out_s = []
                for x in (xs or [])[:5]:
                    if isinstance(x, dict):
                        vals = [str(x[k]) for k in ("condition", "trigger", "text",
                                                    "meaning", "reason", "title",
                                                    "watch", "point")
                                if x.get(k)]
                        out_s.append("；".join(vals) if vals else
                                     json.dumps(x, ensure_ascii=False))
                    else:
                        out_s.append(str(x))
                return out_s
            sector = None
            try:
                _srow = conn.execute("SELECT sector FROM instrument WHERE symbol=?",
                                     (r["symbol"],)).fetchone()
                sector = _srow[0] if _srow else None
            except sqlite3.Error:
                sector = None
            out.append({"night": day, "symbol": r["symbol"], "name": reasons.get("name") or "",
                        "rank": r["rank"], "grade": None, "tier": f"候选#{r['rank']}",
                        "action": trig,
                        "support_n": len(deep.get("support") or []),
                        "against_n": len(deep.get("against") or []),
                        "support": _norm_list(deep.get("support")),
                        "against": _norm_list(deep.get("against")),
                        "sector": sector})
        if out:
            return out
    rows = conn.execute(
        "SELECT night_id, candidate_json, tier, policy_action FROM advisor_tiering"
        " WHERE tier != '回避' ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        try:
            cj = json.loads(r["candidate_json"])
        except Exception:
            cj = {}
        out.append({"night": r["night_id"], "symbol": cj.get("symbol"),
                    "grade": (cj.get("struct_annotation") or {}).get("struct_grade"),
                    "tier": r["tier"], "action": r["policy_action"]})
    return out




# ---------------------------------------------------------------------------
# 发现层（快讯/热榜线索）+ 单标的 K线（含买卖点标注数据）
# ---------------------------------------------------------------------------

def _discovery_visible(title: str, adapter_id: str) -> bool:
    """查询时按当前词表重过滤（v49）：词表演进后旧条目自动重估，
    过滤更新前入库的噪声不再显示，审计数据保留在库中。策略与入库侧
    一致——财经白名单只约束泛热榜（dailyhot），L2 快讯等财经垂直源
    只过黑名单。"""
    from .discovery import is_blocked, is_relevant
    if is_blocked(title):
        return False
    if adapter_id.startswith("dailyhot") and not is_relevant(title):
        return False
    return True



def _cst(x: str) -> str:
    """显示边界统一转换：库存 UTC → +08:00（存储纪律不变：库内永远 UTC，
    只在出 API 前转换——'不是一个模块一个时钟，是同一个钟配三个表'的补表行动）。"""
    if not x:
        return x
    try:
        from datetime import datetime, timezone, timedelta
        dt = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone(timedelta(hours=8))).strftime("%m-%dT%H:%M")
    except ValueError:
        return x

def discovery_list(conn: sqlite3.Connection, limit: int = 120) -> list:  # v195：发现流 30→120 组（用户"看不完"实案，前端滚动容器配套）
    """发现层线索：L2 快媒体 + 热榜（不含官方文档，那是另一面板）。
    v74：原始先归档后，被标 blocked 的条目在查询侧排除（过滤管展示）。"""
    from . import triage as _triage
    _triage.ensure_columns(conn)
    rows = conn.execute(
        "SELECT discovery_id, adapter_id, route_id, title, canonical_url,"
        " retrieved_at, coverage_flags FROM discovery_item"
        " WHERE adapter_id IN ('l2_flash','dailyhot','social')"
        " AND (filter_flags IS NULL OR filter_flags NOT LIKE '%\"blocked\":1%')"
        " ORDER BY retrieved_at DESC LIMIT ?", (limit * 10,)).fetchall()
    out = []
    # v106 同题折叠：标题前 15 字（去数字标点）为组键，组内只显首条 + 计数
    groups: dict = {}
    for r in rows:
        if not _discovery_visible(r["title"], r["adapter_id"]):
            continue
        key = re.sub(r"[0-9０-９:：，。、\"\'\-—()（）]", "", r["title"] or "")[:10]  # v113：15→10，版本后缀不入键
        if key in groups:
            groups[key]["dup_count"] += 1
            continue
        item = {**dict(r), "local_ts": _cst(r["retrieved_at"])[6:], "dup_count": 1}
        groups[key] = item
        out.append(item)
        if len(out) >= limit:
            break
    return out


def symbol_chart(conn: sqlite3.Connection, symbol: str,
                 fills_account: str = "advisor_portfolio",
                 limit: int = 240) -> dict:
    """单标的 K 线数据 + 买卖点标注（B/S 标记来自成交记录）。

    symbol 形如 600176.SH。bar 用 minute_bar（akshare_daily 日线优先，
    无则任意 source 聚合）。返回 None 字段时前端显示无数据。
    """
    sym = symbol.strip().upper()
    if not sym:
        raise ValueError("symbol 必填")
    # v180 双源分离：分钟线（分时/日内在用）与 akshare_daily 日线分桶返回——
    # 旧实现不区分 source 把日线和分钟线按时间戳混排，K线形状被污染（用户"K线明显错误"实案）
    minute_rows = conn.execute(
        "SELECT bar_end_ts, open, high, low, close, volume, amount FROM minute_bar"
        " WHERE symbol = ? AND source != 'akshare_daily'"
        " ORDER BY bar_end_ts DESC LIMIT ?", (sym, limit)).fetchall()
    daily_rows = conn.execute(
        "SELECT bar_end_ts, open, high, low, close, volume, amount FROM minute_bar"
        " WHERE symbol = ? AND source = 'akshare_daily'"
        " ORDER BY bar_end_ts DESC LIMIT 250", (sym,)).fetchall()
    # v180 marks 双账户：模拟成交 + 真实已确认成交（真实成交标 source=real，前端双色渲染）
    paper_marks = conn.execute(
        "SELECT source_ts AS ts, side, price, quantity FROM paper_fill"
        " WHERE account_id = ? AND symbol = ? ORDER BY source_ts",
        (fills_account, sym)).fetchall()
    real_marks = conn.execute(
        "SELECT traded_date || 'T15:00' AS ts, side, price, quantity"
        " FROM real_trade WHERE confirmed_at IS NOT NULL AND symbol = ?"
        " ORDER BY traded_date", (sym,)).fetchall()
    marks = [dict(m, source="paper") for m in paper_marks]
    marks += [dict(m, source="real") for m in real_marks]
    # v183b 回退语义（v201 补回，v206 链式恢复）：无分钟线时 bars 回退为日线——
    # v41 测试契约与无分钟数据标的的降级显示
    out_bars = [dict(r) for r in reversed(minute_rows)] or [dict(r) for r in reversed(daily_rows)]
    return {
        "symbol": sym,
        "bars": out_bars,
        "daily": [dict(r) for r in reversed(daily_rows)],
        "marks": [{"ts": m["ts"], "side": m["side"], "price": m["price"],
                   "quantity": m["quantity"], "source": m["source"]}
                  for m in marks],
    }




# ---------------------------------------------------------------------------
# 盘中/盘后交流（§13.2 / §22.11 user_decision_conversation）
# ---------------------------------------------------------------------------

def chat_list(conn: sqlite3.Connection, conversation: str = "general",
              limit: int = 30) -> list:
    rows = conn.execute(
        "SELECT msg_id, user_message, response, status, context_summary,"
        " rendered_context_hash, created_at FROM user_decision_conversation"
        " WHERE conversation_id=?"
        " ORDER BY created_at DESC LIMIT ?", (conversation, limit)).fetchall()
    return [dict(r) for r in reversed(rows)]


def chat_send(conn: sqlite3.Connection, message: str,
              conversation: str = "general",
              decision_id: Optional[str] = None) -> dict:
    """发一条消息 → 组装可见上下文 → 调 cheap_worker 生成回复。

    纪律（§22.11）：上下文只含当时可见信息（持仓/活跃论点/简报标题/
    快讯标题），不含任何未来数据；回复失败标 error 不阻塞。
    LLM 不可用时返回 pending，由前端轮询或重试。
    """
    if not message.strip():
        raise ValueError("消息不能为空")
    from .db import utcnow
    summary = _build_chat_context(conn)
    msg_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO user_decision_conversation(msg_id, conversation_id,"
        " decision_id, run_id, user_message, rendered_context_hash,"
        " context_summary, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (msg_id, conversation, decision_id, None, message.strip(),
         _hash(summary), summary, "pending", utcnow()))
    conn.commit()
    reply, status = _chat_reply(conn, message.strip(), summary)
    conn.execute("UPDATE user_decision_conversation SET response=?, status=?"
                 " WHERE msg_id=?", (reply, status, msg_id))
    conn.commit()
    return {"msg_id": msg_id, "response": reply, "status": status}


def _build_chat_context(conn: sqlite3.Connection) -> str:
    """组装"当时可见"的聊天上下文（纯确定性，无未来数据）。"""
    parts = []
    pos = conn.execute(
        "SELECT symbol, quantity, cost_price FROM position_lot"
        " WHERE account_id='advisor_portfolio' AND quantity>0").fetchall()
    if pos:
        parts.append("当前模拟持仓: " + "; ".join(
            f"{p['symbol']}×{p['quantity']}@{p['cost_price']}" for p in pos))
    th = conn.execute(
        "SELECT t.symbol, t.thesis_statement FROM ex_ante_thesis t"
        " JOIN decision_validity v ON v.decision_id=t.decision_id"
        " WHERE v.status='ACTIVE' ORDER BY t.created_at DESC LIMIT 3").fetchall()
    if th:
        parts.append("活跃决策: " + "; ".join(
            f"{r['symbol']}({r['thesis_statement'][:40]})" for r in th))
    bf = conn.execute(
        "SELECT title FROM notification ORDER BY created_at DESC LIMIT 5").fetchall()
    if bf:
        parts.append("最近简报: " + "; ".join(b["title"][:30] for b in bf))
    ds = conn.execute(
        "SELECT title FROM discovery_item ORDER BY retrieved_at DESC LIMIT 5").fetchall()
    if ds:
        parts.append("最新发现: " + "; ".join(x["title"][:30] for x in ds))
    return "\n".join(parts) if parts else "（暂无持仓/决策/简报上下文）"


def _chat_reply(conn, message: str, context: str) -> tuple[str, str]:
    from .model_roles import resolve as _resolve
    model = _resolve(conn, "cheap_worker") or "CHEAP_MODEL"
    system = (
        "你是市场辅助系统的盘中交流助手。基于给定上下文回答用户问题；"
        "上下文之外的信息不要编造；不输出买卖指令，只输出解释与参考；"
        "语气简洁专业。若上下文不足以回答，明说不知道。")
    prompt = f"{system}\n\n【当前可见上下文】\n{context}\n\n【用户】{message}"
    try:
        from .llm.client import openai_compatible_client
        from .db import get_env_value
        client = openai_compatible_client(
            model_env=model, base_url=get_env_value("OPENAI_BASE_URL"),
            api_key=get_env_value("OPENAI_API_KEY"))
        data, _cost = client(prompt, 800)
        if isinstance(data, dict):
            txt = data.get("answer") or data.get("content") or json.dumps(
                data, ensure_ascii=False)
        else:
            txt = str(data)
        return txt[:1500], "ok"
    except Exception as exc:
        return f"（模型暂不可用：{type(exc).__name__}，消息已保存，可稍后重试）", "error"


def _hash(s: str) -> str:
    import hashlib
    return hashlib.sha256(s.encode()).hexdigest()[:16]




def trader_activity(conn: sqlite3.Connection, limit: int = 20) -> dict:
    """Trader 全部活动流水：唤醒事件（含 NO_CHANGE 去重后）+ 决策记录。

    唤醒=MarketWatcher 发出的每个 wake_reason；行动=decision_validity 的
    每次审议（APPROVE/VETO/NO_DECISION 的落库痕迹，status 字段即结果）。
    """
    wakes = conn.execute(
        "SELECT symbol, strategy_id, wake_reason, bar_ts, created_at"
        " FROM market_wake_event ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    decisions = conn.execute(
        "SELECT v.decision_id, v.status, v.as_of, v.valid_until, t.symbol,"
        " t.playbook_id FROM decision_validity v"
        " LEFT JOIN ex_ante_thesis t ON t.decision_id = v.decision_id"
        " ORDER BY v.created_at DESC LIMIT ?", (limit,)).fetchall()
    # v62 显示修复：库存 UTC、前端原样渲染导致"04:50"类错乱显示——
    # 出 API 前统一转 +08:00（仅展示层转换，存储与审计保持 UTC 不动）。
    def _cst(x: str) -> str:
        if not x:
            return x
        try:
            from datetime import datetime, timezone, timedelta
            dt = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone(timedelta(hours=8))).strftime("%m-%dT%H:%M")
        except ValueError:
            return x
    # v70：NO_CHANGE 是调度器心跳，不是 Trader 回复——打 kind 标，前端折叠显示
    # "本时段无实质变化"（拍板修正：显示成 Trader 回复是产品误导）
    def _kind(row):
        return "scheduler" if row["wake_reason"] == "NO_CHANGE" else "trader"
    # v91 决策流水补齐：decision_validity 尚无写入方（v72 订单侧未建）——
    # 从审计源 UNION 真实行为留痕（否决/查账/唤醒/碰撞），字段对齐前端渲染
    try:
        for r in conn.execute(
                "SELECT at, action, detail_json FROM audit_log"
                " WHERE action IN ('trader_veto','user_query','event_card_wake',"
                " 'cards_injected','event_candidate_hit')"
                " ORDER BY at DESC LIMIT 10"):
            decisions.append({"decision_id": None, "status": r["action"],
                              "as_of": _cst(r["at"]), "valid_until": None,
                              "created_at": _cst(r["at"]),
                              "detail": (r["detail_json"] or "")[:100]})
    except sqlite3.Error:
        pass
    decisions.sort(key=lambda d: d.get("created_at") or "", reverse=True)
    decisions = decisions[:15]
    return {"wakes": [{**dict(r), "bar_ts": _cst(r["bar_ts"]),
                       "created_at": _cst(r["created_at"]),
                       "kind": _kind(r)} for r in wakes],
            "decisions": [{**dict(r), "as_of": _cst(r["as_of"]) if r.get("as_of") else None,
                           "valid_until": _cst(r["valid_until"]) if r.get("valid_until") else None}
                          for r in decisions]}


def _now() -> str:
    from .db import utcnow
    return utcnow()


def position_reviews(conn: sqlite3.Connection, limit: int = 8) -> list:
    """持仓日研（v202 落库）最新有数据日的全部条目——主栏"盯仓"面板数据源。

    取 MAX(day) 而非"今天"：8:30 槽跑完前展示昨夜批次余温，跑完自动切今日；
    表缺失/无数据安静返回 []（前端面板自行隐藏）。high 优先排序。
    """
    try:
        day = conn.execute("SELECT MAX(day) FROM position_daily_review").fetchone()[0]
    except sqlite3.Error:
        return []
    if not day:
        return []
    rows = conn.execute(
        "SELECT day, symbol, account_type, quantity, cost, watch_level,"
        " payload_json FROM position_daily_review"
        " WHERE day=? ORDER BY CASE watch_level"
        " WHEN 'high' THEN 0 WHEN 'watch' THEN 1 ELSE 2 END, symbol",
        (day,)).fetchall()
    out = []
    for r in rows:
        try:
            payload = json.loads(r["payload_json"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        out.append({
            "day": r["day"], "symbol": r["symbol"], "account_type": r["account_type"],
            "quantity": r["quantity"], "cost": r["cost"], "watch_level": r["watch_level"],
            "facts_delta": payload.get("facts_delta", ""),
            "risk_state": payload.get("risk_state", ""),
            "still_holding_reason": payload.get("still_holding_reason", ""),
            "counter_evidence": payload.get("counter_evidence", ""),
            "exit_review": payload.get("exit_review", ""),
            "flat_view": payload.get("flat_view", ""),
            "position_view": payload.get("position_view", ""),
        })
    return out[:limit]




def _expected_bars_bj(now_bj) -> int:
    """截至北京时刻今日应采到的分钟 bar 数（9:30-11:30 + 13:00-15:00，1 根/分钟）。

    休市日（周末）返回 0——缺口只在交易日盘中有意义；now 注入可测（v210 纪律）。
    """
    if now_bj.weekday() >= 5:
        return 0
    t = now_bj.hour * 60 + now_bj.minute
    am = max(0, min(t, 11 * 60 + 30) - (9 * 60 + 30))
    pm = max(0, min(t, 15 * 60) - (13 * 60))
    return am + pm


def data_health(conn: sqlite3.Connection, now_iso: str = None) -> dict:
    """数据健康（spec §17A.6 DQI 的 MVP）：行情新鲜度 / 槽位心跳 / 来源覆盖 / 宇宙映射。

    全块 fail-soft——单表缺失不影响其他块；北京日期口径（+8 hours）与全库一致。
    周末盘外全部"高龄"属正常，看板只如实呈现年龄。
    """
    out: dict = {"bars": [], "slots": [], "sources": [], "universe": {}}

    # 今日期望 bar 数（北京口径；休市日 0——缺口只在交易日盘中有意义）
    try:
        from datetime import datetime as _dt
        from datetime import timezone as _tz, timedelta as _td
        if now_iso:
            _now = _dt.fromisoformat(str(now_iso).replace("Z", "+00:00"))
            if _now.tzinfo is None:
                _now = _now.replace(tzinfo=_tz.utc)
        else:
            from .db import utcnow as _utcnow
            _now = _dt.fromisoformat(_utcnow().replace("Z", "+00:00"))
        now_bj = _now + _td(hours=8)   # 统一 +8 转北京（与全库北京口径一致）
        expected = _expected_bars_bj(now_bj)
    except Exception:
        expected = 0

    # 行情新鲜度：近两日有 bar 的标的——最新一根的年龄（分钟）+ 今日根数
    try:
        from datetime import datetime, timezone
        rows = conn.execute(
            "SELECT symbol, MAX(bar_end_ts) latest, COUNT(*) n,"
            " SUM(CASE WHEN substr(bar_end_ts,1,10)=date('now','+8 hours')"
            " THEN 1 ELSE 0 END) n_today"
            " FROM minute_bar WHERE bar_end_ts >= date('now','+8 hours','-2 day')"
            " GROUP BY symbol ORDER BY latest DESC LIMIT 40").fetchall()
        for r in rows:
            age_min = None
            try:
                ts = datetime.fromisoformat(str(r["latest"]).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                age_min = int((datetime.now(timezone.utc) - ts).total_seconds() // 60)
            except (TypeError, ValueError):
                pass
            out["bars"].append({"symbol": r["symbol"], "latest": str(r["latest"])[:16],
                                "age_min": age_min, "bars_2d": r["n"], "today": r["n_today"],
                                "expected": expected, "gap": max(0, expected - (r["n_today"] or 0))})
    except sqlite3.Error:
        pass

    # 槽位心跳：关键审计动作今日次数 + 最近落账时间
    try:
        for action, label in [
            ("candidate_deep_research", "深研"),
            ("position_review_day", "持仓日研"),
            ("brief_generated", "简报"),
            ("review_package", "复盘包"),
            ("rapid_context", "快推补充"),
        ]:
            r = conn.execute(
                "SELECT COUNT(*) n, MAX(at) latest FROM audit_log"
                " WHERE action=? AND at >= date('now','+8 hours')", (action,)).fetchone()
            out["slots"].append({"action": action, "label": label,
                                 "today": r["n"] or 0, "latest": (r["latest"] or "")[:16]})
    except sqlite3.Error:
        pass

    # 来源覆盖：今日发现条目按适配器
    try:
        for r in conn.execute(
                "SELECT adapter_id, COUNT(*) n FROM discovery_item"
                " WHERE substr(retrieved_at,1,10)=date('now','+8 hours')"
                " GROUP BY adapter_id ORDER BY n DESC LIMIT 8").fetchall():
            out["sources"].append({"adapter": r["adapter_id"], "today": r["n"]})
    except sqlite3.Error:
        pass

    # 宇宙与映射：instrument 总量/板块覆盖/今日候选
    try:
        u = conn.execute(
            "SELECT COUNT(*) n, SUM(CASE WHEN sector IS NOT NULL AND sector!=''"
            " THEN 1 ELSE 0 END) sec FROM instrument").fetchone()
        out["universe"] = {"instruments": u["n"] or 0, "with_sector": u["sec"] or 0}
        d = conn.execute(
            "SELECT COUNT(DISTINCT symbol) n FROM candidate_list"
            " WHERE list_date=date('now','+8 hours')").fetchone()
        out["universe"]["candidates_today"] = d["n"] or 0
    except sqlite3.Error:
        pass
    return out
