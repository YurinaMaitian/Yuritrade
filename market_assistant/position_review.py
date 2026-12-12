"""position_review.py — 持仓日研（v202，2026-12-11）。

backlog #1（§165 用户反馈版）："持有≠被盯"——8:30 盘前槽对全部持仓（模拟+真实）
做每日快扫：确定性素材组装 → 一次结构化 LLM 调用（candidate_analyst 兜底链）→
落 position_daily_review（flat_view/position_view 分离）→ watch_level=high 时
发 POSITION_RISK 唤醒（Trader 活动流水可见）+ 审计。

规格 §17D.1 合同：事实/推断分栏；持仓本身不得提高事实评分；不预测、不推荐
买卖、不产生订单；可产生风险复核，真实交易永远用户自主。
幂等：UNIQUE(day, symbol, account_type)，同日复跑跳过。
"""

from __future__ import annotations

import json
import sqlite3
import uuid

PROMPT_VERSION = "position_review_v1"

POSITION_REVIEW_DDL = """
CREATE TABLE IF NOT EXISTS position_daily_review (
  review_id INTEGER PRIMARY KEY AUTOINCREMENT,
  day TEXT NOT NULL,
  symbol TEXT NOT NULL,
  account_type TEXT NOT NULL,
  quantity INTEGER NOT NULL DEFAULT 0,
  cost REAL,
  payload_json TEXT NOT NULL,
  facts_delta_json TEXT,
  watch_level TEXT NOT NULL DEFAULT 'ok',
  model TEXT,
  prompt_version TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(day, symbol, account_type)
);
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "facts_delta": {"type": "string"},
        "risk_state": {"type": "string"},
        "still_holding_reason": {"type": "string"},
        "counter_evidence": {"type": "string"},
        "exit_review": {"type": "string"},
        "flat_view": {"type": "string"},
        "position_view": {"type": "string"},
        "watch_level": {"type": "string", "enum": ["ok", "watch", "high"]},
    },
    "required": ["facts_delta", "risk_state", "still_holding_reason",
                 "counter_evidence", "exit_review", "flat_view",
                 "position_view", "watch_level"],
}


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(POSITION_REVIEW_DDL)
    conn.commit()


def _utcnow() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def positions(conn: sqlite3.Connection) -> list:
    """枚举全部持仓：模拟（position_lot 跨账户按 symbol 聚合）+ 真实（real_account.overview）。

    返回 [{symbol, account_type, quantity, cost}]；cost 为 None 表示无法估值。
    """
    out = []
    rows = conn.execute(
        "SELECT symbol, SUM(quantity) q, AVG(cost_price) c"
        " FROM position_lot WHERE quantity>0"
        " GROUP BY symbol").fetchall()
    for r in rows:
        out.append({"symbol": r["symbol"], "account_type": "paper",
                    "quantity": int(r["q"]), "cost": r["c"]})
    try:
        from . import real_account
        ov = real_account.overview(conn)
        for sym, p in (ov.get("positions") or {}).items():
            try:
                qty = int(p.get("quantity") or 0)
                cost = p.get("avg_cost") or p.get("cost")
            except (TypeError, ValueError):
                continue
            if qty > 0:
                out.append({"symbol": sym, "account_type": "real",
                            "quantity": qty, "cost": cost})
    except sqlite3.Error:
        pass
    return out


def build_prompt(conn: sqlite3.Connection, pos: dict, day: str) -> str:
    """确定性素材组装（不联网、可冻结回放）。纪律与 v116/v121 同源。"""
    sym = pos["symbol"]
    from . import issue_tracker, matcher, nightly_screen, trader_ask

    parts = [f"你是持仓日研员。标的 {sym}（{pos['account_type']} 账户，"
             f"持仓 {pos['quantity']} 股"
             + (f"，成本 {float(pos['cost']):.2f}" if pos.get("cost") else "")
             + f"，审计日 {day}）。"]
    parts.append("纪律：事实与推断分栏；不得因已持仓而提高事实评分；不预测价格、"
                 "不推荐买卖；输出严格 JSON 一行，不要任何其他文字。")

    try:
        tech = nightly_screen._tech_summary(conn, sym)
    except Exception:
        tech = None
    if tech:
        parts.append(f"近20日技术摘要（确定性计算）：{tech}")

    try:
        env = trader_ask._env_line(conn, sym)
    except Exception:
        env = None
    if env:
        parts.append(f"环境行：{env}")

    terms = matcher.symbol_terms(conn, sym)
    cards = []
    if terms:
        try:
            like_clauses = " OR ".join("di.title LIKE ?" for _ in terms)
            rows = conn.execute(
                "SELECT ec.created_at, ec.importance, di.title, ec.what"
                " FROM event_card ec JOIN discovery_item di"
                " ON di.discovery_id = ec.discovery_id"
                f" WHERE {like_clauses}"
                " ORDER BY ec.created_at DESC LIMIT 5",
                tuple(terms)).fetchall()
            cards = [dict(r) for r in rows]
        except sqlite3.Error:
            cards = []
    if cards:
        parts.append("24h/近期相关解读卡："
                     + json.dumps(cards, ensure_ascii=False)[:600])

    issue_lines = []
    try:
        for it in issue_tracker.related_issues(conn, sym)[:3]:
            sid = it["issue_id"] if isinstance(it, dict) else it[0]
            summ = issue_tracker.latest_summary(conn, sid)
            txt = summ["content"][:150] if summ else "（暂无摘要）"
            issue_lines.append(f"{sid}: {txt}")
    except Exception:
        issue_lines = []
    if issue_lines:
        parts.append("相关议题（节点状态+摘要）：" + "；".join(issue_lines))

    parts.append("按 schema 输出：facts_delta（相对昨日的事实差异，无则写无）、"
                 "risk_state、still_holding_reason、counter_evidence（反证/未知）、"
                 "exit_review（退出条件复核）、flat_view（空仓视角：现在还会按原逻辑"
                 "开仓吗）、position_view（持仓视角：持有/减仓/退出是否合理）、"
                 "watch_level(ok/watch/high)。flat_view 与 position_view 必须分开写。")
    return "\n".join(parts)


def run_daily(conn: sqlite3.Connection, analyzer, day: str,
              watch_push: bool = True) -> dict:
    """8:30 槽入口。逐持仓深研，幂等；high → POSITION_RISK 唤醒（每标每日一次）。"""
    from .db import audit
    from . import issue_tracker
    ensure_table(conn)
    pos_list = positions(conn)
    if not pos_list:
        return {"positions": 0, "reviewed": 0, "high": 0, "skipped": 0}

    reviewed = skipped = high = 0
    for pos in pos_list:
        key = (day, pos["symbol"], pos["account_type"])
        exists = conn.execute(
            "SELECT review_id FROM position_daily_review"
            " WHERE day=? AND symbol=? AND account_type=?",
            key).fetchone()
        if exists:
            skipped += 1
            continue

        prompt = build_prompt(conn, pos, day)
        try:
            r = analyzer.analyze("position_daily_review", prompt, SCHEMA)
        except Exception as exc:
            audit(conn, "position_review_failed", actor="position_review",
                  detail={"symbol": pos["symbol"], "error": str(exc)[:200]})
            conn.commit()
            continue
        if not getattr(r, "ok", False) or not getattr(r, "structured", None):
            audit(conn, "position_review_failed", actor="position_review",
                  detail={"symbol": pos["symbol"],
                          "error": getattr(r, "error", "not_ok")[:200]})
            conn.commit()
            continue

        data = r.structured
        watch = data.get("watch_level", "ok")
        if watch not in ("ok", "watch", "high"):
            watch = "ok"

        conn.execute(
            "INSERT OR IGNORE INTO position_daily_review"
            " (day, symbol, account_type, quantity, cost, payload_json,"
            "  facts_delta_json, watch_level, model, prompt_version, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (day, pos["symbol"], pos["account_type"], pos["quantity"],
             pos.get("cost"), json.dumps(data, ensure_ascii=False),
             json.dumps({"facts_delta": data.get("facts_delta", "")},
                        ensure_ascii=False),
             watch, getattr(r, "model_env", None), PROMPT_VERSION, _utcnow()))
        try:
            for it in issue_tracker.related_issues(conn, pos["symbol"])[:3]:
                sid = it["issue_id"] if isinstance(it, dict) else it[0]
                issue_tracker.record_ref(
                    conn, sid, summary_version=None,
                    consumer="position_review",
                    consumer_ref=f"{pos['symbol']}:{day}", node_states="")
        except Exception:
            pass
        conn.commit()
        reviewed += 1

        if watch == "high" and watch_push:
            high += 1
            wake_key = f"position_review:{pos['symbol']}:{day}"
            conn.execute(
                "INSERT OR IGNORE INTO market_wake_event"
                " (wake_id, run_id, symbol, strategy_id, wake_key, wake_reason,"
                "  bar_ts, detail, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (f"pwr_{uuid.uuid4().hex[:12]}", "position_review",
                 pos["symbol"], "position_review_v1", wake_key,
                 "POSITION_RISK", day,
                 json.dumps({"source": "position_daily_review",
                             "facts_delta": data.get("facts_delta", "")[:200],
                             "counter_evidence": data.get("counter_evidence", "")[:200]},
                            ensure_ascii=False),
                 _utcnow()))
            audit(conn, "position_review_wakeup", actor="position_review",
                  detail={"symbol": pos["symbol"],
                          "account_type": pos["account_type"],
                          "facts_delta": data.get("facts_delta", "")[:200]})
            conn.commit()

    audit(conn, "position_review_day", actor="position_review",
          detail={"day": day, "positions": len(pos_list),
                  "reviewed": reviewed, "skipped": skipped, "high": high})
    conn.commit()
    return {"positions": len(pos_list), "reviewed": reviewed,
            "high": high, "skipped": skipped}
