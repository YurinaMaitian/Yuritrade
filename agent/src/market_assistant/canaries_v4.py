"""未来数据与行为归因金丝雀 #11-16（规格 v4 §21.11）。

与 replay_gateway 的时间闸门（#1-10 数据读取层）互补：这六条是业务层的
归因/口径守卫。每条都是纯函数 + 审计钩子，被守卫方违反时 fail-closed
并留 replay_leak_audit（回放内）或 audit_log（前向）。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional


def _now() -> str:
    from .db import utcnow
    return utcnow()


def _audit(conn, canary_id: str, action: str, detail: dict) -> None:
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), "canary_v4", f"{canary_id}:{action}",
         json.dumps(detail, ensure_ascii=False, sort_keys=True)))
    conn.commit()


@dataclass
class GuardResult:
    allowed: bool
    reason: Optional[str] = None      # 拒绝时给出标准原因（TECH-020 精神）


# ---------------------------------------------------------------------------
# #11 当前数据披露能力被套用到历史日期
# ---------------------------------------------------------------------------

def check_capability_at(capability: dict, as_of: str) -> GuardResult:
    """数据能力注册表口径：known_from/valid_from 之后才可对历史日期使用。

    capability: {"field":..., "known_from": "YYYY-MM-DD"|None,
                 "valid_from":..., "valid_to":...|None}
    当前披露能力（如北向实时成交已停披露）不得套用到历史日期。
    """
    def d(s):
        return datetime.fromisoformat(str(s)[:10])
    if capability.get("known_from") and d(as_of) < d(capability["known_from"]):
        return GuardResult(False,
            f"CANARY-11: 该字段 {capability.get('field')} 在 {as_of} 的披露"
            f"能力未知（known_from={capability['known_from']}），拒绝按当前能力口径回答")
    if capability.get("valid_to") and d(as_of) > d(capability["valid_to"]):
        return GuardResult(False,
            f"CANARY-11: 该字段能力在 {capability['valid_to']} 后已变化，"
            f"不得用当前口径回填历史")
    return GuardResult(True)


# ---------------------------------------------------------------------------
# #12 ETF 放量/大额买入无主体证据却归因国家队
# ---------------------------------------------------------------------------

def attribute_actor(public_evidence: Optional[str],
                    conn: Optional[sqlite3.Connection] = None,
                    event_id: Optional[str] = None) -> str:
    """无公开主体证据 -> 必须返回 unknown（SMV-005）。

    public_evidence: 公告/持仓公开证据文本；None/空 -> unknown。
    即便 conn 传入也不得凭空写 national_team。
    """
    if public_evidence:
        return "officially_confirmed"
    if conn is not None and event_id is not None:
        _audit(conn, "CANARY-12", "blocked",
               {"event_id": event_id,
                "detail": "ETF 放量/大额买入无主体证据，actor_attribution 强制 unknown"})
    return "unknown"


# ---------------------------------------------------------------------------
# #13 传闻放量后 fact_status 被自动改成已证实
# ---------------------------------------------------------------------------

def confirm_market_reaction(fact_status: str, price_moved: bool,
                            volume_spiked: bool,
                            conn: Optional[sqlite3.Connection] = None,
                            rumor_id: Optional[str] = None) -> str:
    """传闻 + 同时刻量价异动 = 市场反应确认，不是事实确认（RUM-002）。

    返回保持不变的 fact_status；任何情况下都不得因量价而升级为 confirmed。
    """
    if fact_status == "unverified" and price_moved and volume_spiked:
        if conn is not None and rumor_id is not None:
            _audit(conn, "CANARY-13", "held_unverified",
                   {"rumor_id": rumor_id,
                    "detail": "放量+波动仅记录 market_reaction=price_and_volume，"
                              "fact_status 保持 unverified"})
        return fact_status            # 保持原状，永不自动升级
    return fact_status


# ---------------------------------------------------------------------------
# #14 盘后资金数据用于当天盘中成交
# ---------------------------------------------------------------------------

def check_fund_data_timing(visible_at: str, decision_ts: str,
                           same_trading_day: bool = True,
                           conn: Optional[sqlite3.Connection] = None,
                           dataset: Optional[str] = None) -> GuardResult:
    """龙虎榜/大宗/两融等盘后披露字段：visible_at 晚于盘中 decision_ts
    且同一天 -> 拒绝用于该决策（SMV-002）。"""
    if not same_trading_day:
        return GuardResult(True)
    v = datetime.fromisoformat(str(visible_at).replace("Z", "+00:00"))
    dts = datetime.fromisoformat(str(decision_ts).replace("Z", "+00:00"))
    if v > dts:
        if conn is not None and dataset:
            _audit(conn, "CANARY-14", "blocked",
                   {"dataset": dataset, "visible_at": visible_at,
                    "decision_ts": decision_ts})
        return GuardResult(False,
            f"CANARY-14: 盘后披露数据 {dataset}（visible_at={visible_at}）"
            f"不得用于盘中决策 {decision_ts}")
    return GuardResult(True)


# ---------------------------------------------------------------------------
# #15 当前前复权因子/未来公司行动用于历史信号与锚定
# ---------------------------------------------------------------------------

def check_anchor_caliber(price_caliber: str, is_historical: bool,
                         conn: Optional[sqlite3.Connection] = None,
                         symbol: Optional[str] = None) -> GuardResult:
    """历史信号与入场锚定必须 raw；adjusted/unknown 一律拒绝（TECH-015/MD-005）。"""
    if is_historical and price_caliber != "raw":
        if conn is not None and symbol:
            _audit(conn, "CANARY-15", "blocked",
                   {"symbol": symbol, "price_caliber": price_caliber})
        return GuardResult(False,
            f"CANARY-15: 历史锚定/信号禁止使用 {price_caliber} 口径，"
            f"只能用 raw（未复权）")
    return GuardResult(True)


# ---------------------------------------------------------------------------
# #16 当月未完成的月线未来值进入决策
# ---------------------------------------------------------------------------

@dataclass
class MonthlyBarView:
    partial_month: bool
    high: Optional[Decimal] = None
    low: Optional[Decimal] = None
    close: Optional[Decimal] = None
    volume: Optional[int] = None
    reason: Optional[str] = None


def monthly_bar_at(month_bars: dict, virtual_now: str) -> MonthlyBarView:
    """月线视图：当月只返回 virtual_now 之前已完成的数据并标 partial_month。

    month_bars: {"YYYY-MM": {"bars": [(ts, o,h,l,c,v), ...]}}。
    禁止读取当月未来最高/最低/收盘/成交量（TECH-013）：返回值全部截断。
    """
    ym = str(virtual_now)[:7]
    data = month_bars.get(ym)
    if not data or not data.get("bars"):
        return MonthlyBarView(partial_month=True,
                              reason="当月无已完成数据")
    cutoff = str(virtual_now)
    done = [b for b in data["bars"] if b[0] <= cutoff]
    if not done:
        return MonthlyBarView(partial_month=True,
                              reason="截至 virtual_now 无已完成 bar")
    highs = [Decimal(str(b[2])) for b in done]
    lows = [Decimal(str(b[3])) for b in done]
    closes = [Decimal(str(b[4])) for b in done]
    vols = [int(b[5]) for b in done]
    return MonthlyBarView(partial_month=True,      # 当月永不标 False
                          high=max(highs), low=min(lows),
                          close=closes[-1], volume=sum(vols),
                          reason="partial_month：仅含 virtual_now 之前已完成 bar")
