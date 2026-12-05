"""社交检索包与传闻溯源（v3 §5.6，SOC/RUM 系列）。

接入顺序遵守规格：官方 API → 合规授权 → 平台允许的公开访问 → 用户主动转发。
本模块先落地不依赖任何平台爬虫的两条合法通路：
1. 版本化 social_query_pack（实体/别名/产品/上下游词库，SOC-001）；
2. 用户主动转发的传闻入口（QQ/网页贴链接或原文，SOC-004）→ rumor_case
   （fact_status=unverified，market_reaction 独立记录，RUM-002 语义）。

用户转发的真实传闻可冻结为 synthetic 事件，按原始时间戳注入模拟实验室
——信息源不再只有公告。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Optional

from .db import audit, utcnow
from .synthetic import SyntheticEvent

# ---------------------------------------------------------------------------
# 查询包（版本化实体词库）
# ---------------------------------------------------------------------------


@dataclass
class QueryPack:
    pack_id: str
    symbol: str
    terms: list[str]                    # 代码/现名/历史简称/全称/别名/品牌/产品/客户/供应商
    valid_from: str
    valid_to: Optional[str] = None
    version: int = 1
    reviewed_by: Optional[str] = None


def save_pack(conn: sqlite3.Connection, pack: QueryPack) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO social_query_pack(pack_id, symbol, terms_json,"
        " valid_from, valid_to, version, reviewed_by, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (pack.pack_id, pack.symbol, json.dumps(pack.terms, ensure_ascii=False),
         pack.valid_from, pack.valid_to, pack.version, pack.reviewed_by, utcnow()))
    conn.commit()


def match_symbol(conn: sqlite3.Connection, text: str, as_of: Optional[str] = None) -> Optional[str]:
    """SOC-001：文本中的实体词命中查询包 → 标的（别名/产品名都可发现）。"""
    text_l = text.lower()
    rows = conn.execute("SELECT symbol, terms_json, valid_from, valid_to FROM social_query_pack").fetchall()
    for r in rows:
        if as_of and not (r["valid_from"] <= as_of and (r["valid_to"] is None or r["valid_to"] > as_of)):
            continue
        for term in json.loads(r["terms_json"]):
            if term and term.lower() in text_l:
                return r["symbol"]
    return None


# ---------------------------------------------------------------------------
# 用户转发传闻入口 → rumor_case
# ---------------------------------------------------------------------------


@dataclass
class ForwardedRumor:
    text: str
    source_url: str = ""                 # 可为空（口述传闻）
    platform: str = "user_forward"
    published_at: Optional[str] = None   # 原帖时间，未知则空（保守处理）


def ingest_forwarded(conn: sqlite3.Connection, rumor: ForwardedRumor,
                     reviewer: str = "user") -> str:
    """SOC-004：用户转发 → 待核实传闻。事实状态独立记录。"""
    case_id = str(uuid.uuid4())
    symbol = match_symbol(conn, rumor.text)
    earliest = rumor.published_at or ""   # 未知不编造（§5.6.3）
    conn.execute(
        "INSERT INTO rumor_case(case_id, symbol, text, source_url, platform,"
        " fact_status, market_reaction, earliest_known_at, origin_kind, created_at)"
        " VALUES (?,?,?,?,?, 'unverified', 'none', ?, 'user_forward', ?)",
        (case_id, symbol, rumor.text, rumor.source_url, rumor.platform,
         earliest, utcnow()))
    conn.commit()
    audit(conn, "rumor_forwarded", actor=reviewer,
          detail={"case_id": case_id, "symbol": symbol,
                  "has_url": bool(rumor.source_url)})
    return case_id


def record_market_reaction(conn: sqlite3.Connection, case_id: str,
                           reaction: str, evidence_ts: str) -> None:
    """RUM-002：量/价反应只更新 market_reaction，永不改变 fact_status。"""
    assert reaction in ("none", "price", "volume", "price_and_volume")
    conn.execute(
        "UPDATE rumor_case SET market_reaction=?, reaction_evidence_ts=? WHERE case_id=?",
        (reaction, evidence_ts, case_id))
    conn.commit()
    audit(conn, "rumor_market_reaction", actor="system",
          detail={"case_id": case_id, "reaction": reaction, "ts": evidence_ts})


def rumor_to_synthetic(case: dict, visible_at: str) -> SyntheticEvent:
    """冻结的真实传闻 → 模拟实验室合成事件（保留原帖内容）。"""
    return SyntheticEvent(
        kind="rumor", symbol=case["symbol"] or "",
        visible_at=visible_at,
        payload={"title": f"[真实传闻·用户转发] {case['text'][:40]}",
                 "content": case["text"],
                 "rumor_case_id": case["case_id"],
                 "source_url": case["source_url"]})


# ---------------------------------------------------------------------------
# 平台适配器注册表（SOC-003：未评审/需绕过的一律拒绝）
# ---------------------------------------------------------------------------

PLATFORM_STATUS = ("approved", "pending_review", "rejected_no_bypass")


def review_platform(conn: sqlite3.Connection, platform: str, status: str,
                    note: str, reviewer: str) -> None:
    assert status in PLATFORM_STATUS
    conn.execute(
        "INSERT OR REPLACE INTO platform_capability(platform, status, note,"
        " reviewer, reviewed_at) VALUES (?,?,?,?,?)",
        (platform, status, note, reviewer, utcnow()))
    conn.commit()
