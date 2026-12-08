"""漏斗诊断（Gate 0，2026-12-07 规划拍板）：把"系统到底跑到哪一环"变成一张表。

阶段定义（拍板版）：
  fetch → parse → filter_drop → discovery_saved → deep_read → event_card
  → universe → candidate → active_quote_pool → feature_ready → setup → trigger
  → entry_plan → wake → actual_agent_call → APPROVE/VETO/NO_DECISION → order → fill

诚实原则：未采集的阶段显示 null + 原因说明（不填 0 冒充"跑了但没过"）。
v70 埋点（filter_flags）与 v72（解读卡/唤醒）落地后，null 逐步变实数。
"""
from __future__ import annotations

import sqlite3
from typing import Optional


def _cnt(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> Optional[int]:
    try:
        row = conn.execute(sql, args).fetchone()
        return row[0] if row is not None else None
    except sqlite3.Error:   # 表不存在（未迁移）→ 视为未采集
        return None


def summary(conn: sqlite3.Connection, day: Optional[str] = None) -> dict:
    """当日（本地日期 YYYY-MM-DD，缺省=今天）全链路漏斗计数。"""
    if day is None:
        from .live_review import LiveReview
        from datetime import datetime, timezone, timedelta
        day = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")

    like = day + "%"
    funnel = {r["stage"]: r["s"] for r in conn.execute(
        "SELECT stage, SUM(count) s FROM strategy_funnel_daily WHERE day=?"
        " GROUP BY stage", (day,))} if _cnt(conn, "SELECT 1 FROM strategy_funnel_daily LIMIT 1") is not None else {}

    stages = {
        # —— 发现层 ——
        "fetch":          None,   # v70：来源适配器逐源计数（成功/失败/限流）
        "parse":          None,   # v70：解析成功/失败
        "filter_drop":    None,   # v70：filter_flags 埋点后实数（原始先归档，过滤管展示）
        "discovery_saved": _cnt(conn, "SELECT COUNT(*) FROM discovery_item WHERE retrieved_at LIKE ?", (like,)),
        "deep_read":      _cnt(conn, "SELECT COUNT(*) FROM event_card WHERE created_at LIKE ?", (like,)),
        "event_card":     _cnt(conn, "SELECT COUNT(*) FROM event_card WHERE created_at LIKE ?", (like,)),
        # —— 候选与行情池 ——
        "universe":       _cnt(conn, "SELECT COUNT(*) FROM instrument WHERE list_status='L'"),
        "candidate":      _cnt(conn, "SELECT COUNT(*) FROM candidate_list WHERE list_date=?", (day,)),
        "active_quote_pool": None,  # forward --symbols 运行时态，未入表
        # —— 策略漏斗（strategy_funnel_daily 实数）——
        "feature_ready":  funnel.get("feature_ready"),
        "setup":          funnel.get("setup"),
        "trigger":        funnel.get("trigger"),
        "entry_plan":     funnel.get("entry_plan"),
        "order":          funnel.get("order"),
        "fill":           funnel.get("fill"),
        "no_fill":        funnel.get("no_fill"),
        # —— 唤醒与 Agent ——
        "wake":           _cnt(conn, "SELECT COUNT(*) FROM market_wake_event WHERE created_at LIKE ?", (like,)),
        "actual_agent_call": _cnt(conn,
            "SELECT COUNT(*) FROM llm_analysis_run WHERE purpose='trader_periodic_review'"
            " AND created_at LIKE ?", (like,)),
        "veto":           _cnt(conn, "SELECT COUNT(*) FROM audit_log WHERE action='trader_veto' AND at LIKE ?", (like,)),
        "approve":        None,   # v72：决策结构化落表后实数（现仅审计 detail 内含 decided 数）
        "event_signal":   _cnt(conn, "SELECT COUNT(*) FROM event_signal WHERE day=?", (day,)),
        "event_order":    _cnt(conn, "SELECT COUNT(*) FROM strategy_funnel_daily WHERE day=? AND strategy_id='event_technical_v1' AND stage='order'", (day,)),
        "brief":          _cnt(conn, "SELECT COUNT(*) FROM audit_log WHERE action='brief_generated' AND at LIKE ?", (like,)),
    }
    notes = {
        "fetch/parse": "v70 来源埋点未做",
        "filter_drop": "v70 filter_flags 埋点后实数；当前为过滤前归档改造项",
        "deep_read/event_card": "v72 解读卡未建",
        "universe": "宇宙播种未做",
        "active_quote_pool": "运行时态未入表",
        "approve": "v72 决策结构化落表后实数",
        "actual_agent_call": "v72 前仅 live_review 的 trader_periodic_review；v72 后有事件卡唤醒调用",
    }
    return {"day": day, "stages": stages, "notes": notes}


def render(conn: sqlite3.Connection, day: Optional[str] = None) -> str:
    """人读版漏斗表（诊断脚本 / 运维手册用）。"""
    s = summary(conn, day)
    lines = [f"漏斗诊断 {s['day']}（None=未采集，0=跑了没过）"]
    for k, v in s["stages"].items():
        mark = "  " if v is not None else "· "
        lines.append(f"  {mark}{k:<20} {v if v is not None else '— 未采集'}")
    return "\n".join(lines)
