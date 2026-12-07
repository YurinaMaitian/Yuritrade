"""每日复盘包（v80，2026-12-07）：四账本的日级 MVP 实例。

15:05（收盘数据全部落库后）自动汇总当日事实账目 + LLM 点评，落 notification
（简报面板可见，web 通道）。纪律：账目全由确定性 SQL 汇总（LLM 不碰数字），
LLM 只做点评/问题/明日关注；数据缺失的项如实写"无数据"，不编造。
"""
from __future__ import annotations

import json
import os
import sqlite3
from typing import Optional

from .db import audit

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "good": {"type": "string"},
        "problems": {"type": "string"},
        "tomorrow": {"type": "string"},
    },
    "required": ["summary", "tomorrow"],
}


def _g(conn, sql, args, default=None):
    try:
        return conn.execute(sql, args).fetchone()[0]
    except sqlite3.Error:
        return default


def collect_facts(conn: sqlite3.Connection, day: str) -> dict:
    """当日事实账目（确定性；缺失项 None，不填 0 冒充）。"""
    like = day + "%"
    funnel = {}
    try:
        funnel = {r["stage"]: r["s"] for r in conn.execute(
            "SELECT stage, SUM(count) s FROM strategy_funnel_daily WHERE day=?"
            " GROUP BY stage", (day,))}
    except sqlite3.Error:
        pass
    purposes = []
    try:
        purposes = [tuple(r) for r in conn.execute(
            "SELECT purpose, COUNT(*) FROM llm_analysis_run WHERE created_at LIKE ?"
            " GROUP BY purpose ORDER BY 2 DESC", (like,))]
    except sqlite3.Error:
        pass
    return {
        "day": day,
        "discovery": _g(conn, "SELECT COUNT(*) FROM discovery_item WHERE retrieved_at LIKE ?", (like,)),
        "official_docs": _g(conn, "SELECT COUNT(*) FROM official_document WHERE created_at LIKE ?", (like,)),
        "orders": _g(conn, "SELECT COUNT(*) FROM paper_order WHERE created_at LIKE ?", (like,)),
        "fills": _g(conn, "SELECT COUNT(*) FROM paper_fill WHERE created_at LIKE ?", (like,)),
        "fees": _g(conn, "SELECT ROUND(SUM(CAST(fee AS REAL)), 2) FROM paper_fill WHERE created_at LIKE ?", (like,)),
        "cards": _g(conn, "SELECT COUNT(*) FROM event_card WHERE created_at LIKE ?", (like,)),
        "wakes_non_nochange": _g(conn, "SELECT COUNT(*) FROM market_wake_event WHERE created_at LIKE ? AND wake_reason != 'NO_CHANGE'", (like,)),
        "funnel": funnel,
        "llm_calls": _g(conn, "SELECT COUNT(*) FROM llm_analysis_run WHERE created_at LIKE ?", (like,)),
        "llm_purposes": purposes,
    }


def _facts_text(f: dict) -> str:
    def n(k):
        v = f.get(k)
        return v if v is not None else "无数据"
    funnel = " ".join(f"{k}={v}" for k, v in (f.get("funnel") or {}).items()) or "无"
    purposes = ", ".join(f"{p}:{c}" for p, c in (f.get("llm_purposes") or [])) or "无"
    return (f"日期 {f['day']}\n发现层入库 {n('discovery')} 条 / 官方公告 {n('official_docs')} 篇\n"
            f"模拟订单 {n('orders')} 笔 / 成交 {n('fills')} 笔 / 费用合计 {n('fees')}\n"
            f"解读卡 {n('cards')} 张 / 非心跳唤醒 {n('wakes_non_nochange')} 次\n"
            f"策略漏斗：{funnel}\n"
            f"LLM 调用 {n('llm_calls')} 次（{purposes}）")


def build_review_package(conn: sqlite3.Connection, analyzer, day: Optional[str] = None,
                         channel: Optional[str] = None) -> Optional[str]:
    from datetime import datetime, timezone, timedelta
    if day is None:
        day = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    channel = channel or os.environ.get("MA_BRIEF_CHANNEL", "web")
    facts = collect_facts(conn, day)
    prompt = (
        "你是复盘员。基于以下**当日事实账目**（已由代码精确统计，不得改动数字）"
        "写一份简洁复盘 JSON：\nsummary(一句话总览) / good(今天做得好的) / "
        "problems(问题与风险) / tomorrow(明日关注，含具体触发条件)。"
        "无成交、无信号都是正常态，不许编造交易。\n" + _facts_text(facts))
    try:
        result = analyzer.analyze("review_package", prompt, SCHEMA)
    except Exception as exc:
        audit(conn, "review_package_failed", actor="reviews_daily",
              detail={"day": day, "error": str(exc)[:160]})
        return None
    if not getattr(result, "ok", False):
        audit(conn, "review_package_not_ok", actor="reviews_daily",
              detail={"day": day, "error": str(getattr(result, "error", "") or "")[:160]})
        return None
    out = result.structured or {}
    body = (f"事实账目：\n{_facts_text(facts)}\n\n"
            f"总览：{out.get('summary','')}\n"
            f"做得好：{out.get('good','-')}\n"
            f"问题：{out.get('problems','-')}\n"
            f"明日关注：{out.get('tomorrow','')}")
    from .notifications.outbox import enqueue
    try:
        nid = enqueue(conn, channel, f"复盘包 {day}", body,
                      dedup_key=f"review:{day}", priority="p1")
    except Exception as exc:
        audit(conn, "review_package_enqueue_failed", actor="reviews_daily",
              detail={"day": day, "error": str(exc)[:160]})
        return None
    audit(conn, "review_package", actor="reviews_daily", detail={"day": day, "notif_id": nid})
    return nid
