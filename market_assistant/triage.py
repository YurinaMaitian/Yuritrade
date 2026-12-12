"""分诊（v70，规划拍板版）+ 原始先归档支撑（2026-12-07）。

拍板字段（v70-v72 实施规格 §1）：
    source_tier / importance(low|medium|high|critical|unknown) /
    relevance(0-1 或 null+理由) / urgency / actionability(none|watch|trader_review|position_risk) /
    fact_status / deep_read_recommendation（模型建议，供确定性预算调度器消费）

v70 为**确定性规则预填**；LLM 分诊器（影子 A/B 过最小门禁后）替换 fill() 内部实现，
字段契约不变——消费方（简报排序/前端/唤醒规则）无感切换。

原始先归档（拍板）：被黑名单拦截的快讯条目**仍入库**（filter_flags 标 blocked），
过滤只控制展示与深加工——"过滤发生在归档前 = 永远不知道漏了什么"。
dailyhot 泛热榜量太大（百条/轮），拦截条目不计条存档而是计入 filter_stats
每轮统计（原始数/丢弃数/入库数），供每日来源覆盖报告使用（防刷库的务实折中）。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Optional

KEYWORDS_HIGH = ["政治局", "国常会", "央行", "证监会", "交易所", "发改委", "工信部",
                 "财政部", "商务部", "退市", "停牌", "复牌", "增持", "减持", "重组",
                 "并购", "中标", "订单", "涨停", "跌停", "立案", "问询", "处罚", "风险"]
KEYWORDS_MEDIUM = ["板块", "行业", "ETF", "创新高", "创新低", "放量", "缩量", "回购",
                   "分红", "业绩", "预告", "净流入", "净流出", "北向", "龙虎榜"]

_columns_done: set = set()


def ensure_columns(conn: sqlite3.Connection) -> None:
    """discovery_item 增加 filter_flags/triage 列（幂等；老库自动迁移）。"""
    # v114：去掉 id(conn) 缓存——CPython 会复用已回收对象的 id，跨连接测试会话中
    # 会误判"已处理"而跳过 ALTER（v41 老测试 OperationalError 实案）；PRAGMA 本身廉价
    cols = {r[1] for r in conn.execute("PRAGMA table_info(discovery_item)")}
    if "filter_flags" not in cols:
        conn.execute("ALTER TABLE discovery_item ADD COLUMN filter_flags TEXT DEFAULT '{}'")
    if "triage" not in cols:
        conn.execute("ALTER TABLE discovery_item ADD COLUMN triage TEXT")
    conn.execute("""CREATE TABLE IF NOT EXISTS filter_stats(
        at TEXT, adapter_id TEXT, route_id TEXT,
        fetched INTEGER, dropped_blocked INTEGER, dropped_allowlist INTEGER, saved INTEGER)""")
    conn.commit()


def fill(conn: Optional[sqlite3.Connection], item: dict) -> dict:
    """确定性分诊预填（v70 规则版）。LLM 版替换本函数内部，字段契约不变。"""
    title = str(item.get("title") or "")
    adapter = str(item.get("adapter_id") or "")
    tier = 2 if adapter in ("l2_flash", "ths") else 3   # L2 持牌媒体级；泛热榜 L3

    if any(k in title for k in KEYWORDS_HIGH):
        importance = "high"
    elif any(k in title for k in KEYWORDS_MEDIUM):
        importance = "medium"
    else:
        importance = "low"

    relevance = None
    relevance_reason = None
    if conn is not None:
        try:
            syms = [r[0] for r in conn.execute(
                "SELECT DISTINCT symbol FROM paper_order LIMIT 50").fetchall()]
            # v105：真实上报持仓（R4）同样是 relevance 源
            try:
                syms += [r[0] for r in conn.execute(
                    "SELECT DISTINCT symbol FROM real_trade_report"
                    " WHERE status='pending_confirmation' OR status='confirmed' LIMIT 50").fetchall()]
            except sqlite3.Error:
                pass
        except sqlite3.Error:
            syms = []
        hit = [s for s in syms if s and (s[:6] in title or s in title)]
        if hit:
            relevance = 1.0
            relevance_reason = "提及持仓/订单标的 " + ",".join(hit[:3])

    if importance == "high" and relevance:
        actionability = "trader_review"
    elif importance == "high":
        actionability = "watch"
    else:
        actionability = "none"

    return {
        "source_tier": tier,
        "importance": importance,
        "relevance": relevance,
        "relevance_reason": relevance_reason,
        "urgency": "same_day" if importance == "high" else None,
        "actionability": actionability,
        "fact_status": item.get("fact_status") or "unverified",
        "deep_read_recommendation": bool(importance == "high" and adapter == "l2_flash"),
        "triage_version": "deterministic_v70",
    }


def record_filter_stats(conn: sqlite3.Connection, adapter_id: str, route_id: str,
                        fetched: int, dropped_blocked: int, dropped_allowlist: int,
                        saved: int, at: str) -> None:
    ensure_columns(conn)
    conn.execute(
        "INSERT INTO filter_stats(at, adapter_id, route_id, fetched, dropped_blocked,"
        " dropped_allowlist, saved) VALUES(?,?,?,?,?,?,?)",
        (at, adapter_id, route_id, fetched, dropped_blocked, dropped_allowlist, saved))

LLM_SCHEMA = {
    "type": "object",
    "properties": {
        "importance": {"enum": ["low", "medium", "high", "critical"]},
        "relevance": {"type": ["number", "null"]},
        "relevance_reason": {"type": ["string", "null"]},
        "actionability": {"enum": ["none", "watch", "trader_review", "position_risk"]},
        "fact_status": {"enum": ["official", "unverified", "disputed"]},
    },
    "required": ["importance", "actionability", "fact_status"],
}


def fill_llm(conn, analyzer, item: dict) -> Optional[dict]:
    """v97 影子分诊：LLM 判定 importance/actionability/fact_status（deterministic_v70
    的 source_tier/urgency/deep_read 保留）；与确定性版分歧计数审计——
    影子期并存，A/B 对照达标前不切换下游消费。"""
    prompt = (
        "你是消息分诊员。对这条快讯判定并仅输出 JSON："
        "importance(low/medium/high/critical：事件量级与政策级别，勿因题材热门虚高)、"
        "relevance(0-1 与A股投资者的相关度或 null)、relevance_reason、"
        "actionability(none/watch/trader_review/position_risk)、"
        "fact_status(official/unverified/disputed)。\n快讯：" + str(item.get("title") or "")[:300])
    try:
        result = analyzer.analyze("triage_llm", prompt, LLM_SCHEMA)
    except Exception:
        return None
    if not getattr(result, "ok", False):
        return None
    out = result.structured or {}
    try:
        det = json.loads(item.get("triage") or "{}")
    except ValueError:
        det = {}
    if not det.get("source_tier"):   # v97.1：空 triage 先跑确定性版拿底字段
        det = fill(conn, item)
    merged = dict(det)
    merged.update({k: out.get(k) for k in
                   ("importance", "relevance", "relevance_reason",
                    "actionability", "fact_status") if k in out})
    merged["triage_version"] = "llm_v1_shadow"
    merged["det_importance"] = det.get("importance")
    if out.get("importance") != det.get("importance"):
        try:
            from .db import audit
            audit(conn, "triage_disagreement", actor="triage",
                  detail={"title": str(item.get("title") or "")[:80],
                          "llm": out.get("importance"), "det": det.get("importance")})
        except Exception:
            pass
    return merged

