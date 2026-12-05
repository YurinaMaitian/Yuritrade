"""Playbook 执行器：日线价格行为策略接进撮合（v4 §8.6 分层：
Feature→Setup→Trigger→EntryPlan→(Agent)→Risk→Order→Fill）。

大阳不破为例：每日收盘后用已完成日线扫描 → 信号（技术基线文档为证据）
→ EntryPlan（区间由代码生成）→ 次日开盘限价单（区间映射）→
成交/未成交带漏斗原因码。LLM 不参与数值。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from decimal import Decimal
from typing import Optional

from . import funnel as F
from . import signals as ma_signals
from .db import utcnow
from .entry_plan import create_plan, zone_limit_price
from .playbook_bigyang import BigYangParams, DailyBar, scan

STRATEGY_ID = "big_yang_hold_v1"
PARAMS = BigYangParams()


def ensure_playbook_document(conn: sqlite3.Connection) -> str:
    """技术 Playbook 定义注册为证据文档（同 technical.py 模式）。"""
    row = conn.execute(
        "SELECT doc_id FROM official_document WHERE source_id='playbook_bigyang'"
    ).fetchone()
    if row:
        return row["doc_id"]
    definition = ("big_yang_hold_v1: body>=5%, close_pos>=80%, vol>=1.5xVMA20; "
                  "anchor=low; 3 confirmation sessions; entry zone anchor..+0.5%; "
                  "invalidation=t0.low; next-tradable execution.")
    digest = hashlib.sha256(definition.encode()).hexdigest()
    doc_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO official_document(doc_id, source_id, source_url, sha256, path,"
        " content_type, published_at, title, fetched_at, dedup_key, visible_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (doc_id, "playbook_bigyang", "internal://big_yang_hold_v1", digest,
         "internal", "text/plain", "1970-01-01", "big_yang_hold_v1 定义",
         utcnow(), "playbook-bigyang-v1", "1970-01-01T00:00:00"))
    conn.commit()
    return doc_id


def run_day(conn: sqlite3.Connection, engine, symbol: str,
            daily_history: list[DailyBar], trade_date: str,
            next_open: Optional[Decimal],
            trader_fn=None, run_id: str = "playbook") -> dict:
    """trader_fn(ctx, rendered_prompt) -> dict：Agent 轨消融层（v4 §20.1）。
    None = 规则轨直执行（默认）；提供时 LLM 只能 APPROVE/否决已注册计划，
    否决记录 agent_rejected 原因码并留提示词审计。"""
    """每日收盘后扫描一次。daily_history 含当日（全部已完成）。
    next_open 为下一交易日第一分钟开盘价（用于限价映射）。"""
    out = {"setups": 0, "signals": 0, "orders": 0, "reason": None}
    F.record_stage(conn, trade_date, symbol, STRATEGY_ID, "feature_ready")
    sigs = scan(daily_history, symbol, PARAMS)
    F.record_stage(conn, trade_date, symbol, STRATEGY_ID, "setup",
                   ref_id=f"scan:{trade_date}:{len(sigs)}")
    out["setups"] = len(sigs)
    if not sigs:
        out["reason"] = "setup_not_found"
        return out
    doc_id = ensure_playbook_document(conn)
    s = sigs[-1]                       # 最新确认信号
    F.record_stage(conn, trade_date, symbol, STRATEGY_ID, "trigger",
                   ref_id=s.feature_hash)
    event_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO document_event(event_id, doc_id, symbol, event_type, importance,"
        " half_life_minutes, title, published_at, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (event_id, doc_id, symbol, "other", "normal", 240,
         f"大阳不破确认（t0={s.t0_date}）", trade_date, utcnow()))
    conn.commit()
    signal_id = ma_signals.create_signal(
        conn, event_id=event_id, doc_id=doc_id, symbol=symbol, raw_direction=1,
        confidence=Decimal("0.5"),
        reasoning=(f"big_yang_hold_v1：{s.t0_date} 大阳线后三日不破低点 "
                   f"{s.anchor_price}（规则信号，未校准）"),
        model_env="RULES", direction_multiplier=Decimal("1"))
    F.record_stage(conn, trade_date, symbol, STRATEGY_ID, "entry_plan",
                   ref_id=signal_id)
    plan_id = create_plan(
        conn, signal_id=signal_id, playbook_id=STRATEGY_ID,
        playbook_version=PARAMS.config_hash(), symbol=symbol, side="buy",
        zone_lower=s.zone_lower, zone_upper=s.zone_upper,
        invalidation=s.invalidation,
        valid_until=f"{trade_date}T23:59:59+08:00",
        feature_snapshot_hash=s.feature_hash, config_hash=PARAMS.config_hash(),
        order_ttl_minutes=int(engine.order_ttl_minutes),
        max_chase_pct=PARAMS.chase_max_pct)
    out["signals"] = 1
    # ---- Agent 轨（消融）：LLM 审议，只能引用 plan_id，否决即止 ----
    if trader_fn is not None:
        from .trader import (
            DecisionContext, build_rendered_message, parse_proposal,
            validate_proposal_against_context, audit_call, ProposalError,
        )
        ctx = DecisionContext(
            run_id=run_id, virtual_now=f"{trade_date}T15:00:00+08:00",
            symbol=symbol, playbook_id=STRATEGY_ID,
            playbook_version=PARAMS.config_hash(), signal_id=signal_id,
            trigger_id=f"trg:{s.feature_hash}",
            feature_snapshot_hash=s.feature_hash,
            raw_price=str(next_open) if next_open is not None else None)
        rendered = build_rendered_message(ctx)
        raw_out, _cost = None, None
        try:
            raw_out = trader_fn(ctx, rendered)
            ok = True
        except Exception:
            ok = False
        try:
            proposal = parse_proposal(raw_out) if raw_out else None
            validate_proposal_against_context(proposal, ctx) if proposal else None
            approved = (proposal is not None
                        and proposal.decision in ("BUY_PROPOSAL", "SELL_PROPOSAL")
                        and proposal.entry_plan_id == plan_id)
        except ProposalError:
            approved = False
        audit_call(conn, run_id, ctx, rendered,
                   (proposal.raw if proposal else raw_out), ok=approved)
        F.record_stage(conn, trade_date, symbol, STRATEGY_ID, "proposal",
                       ref_id=signal_id)
        if not approved:
            F.record_stage(conn, trade_date, symbol, STRATEGY_ID, "no_fill",
                           "agent_rejected", signal_id)
            out["reason"] = "agent_rejected"
            out["orders"] = 0
            return out
    if next_open is None:
        out["reason"] = "entry_zone_not_touched"     # 无下一交易日数据
        return out
    plan = __import__("src.market_assistant.entry_plan", fromlist=["load_plan"]).load_plan(conn, plan_id)
    limit = zone_limit_price(plan, "buy", next_open)
    # 仓位：单笔 5% NAV 目标（与 paper.single_order_target_nav_pct 一致），整手
    nav = engine.account.reconcile({symbol: next_open})["nav"]
    qty = int(nav * Decimal("0.05") / limit) // engine.lot_size * engine.lot_size
    if qty <= 0:
        out["reason"] = "risk_rejected"
        return out
    # 订单（引用 signal；风控走引擎既有规则）
    order = engine.submit(__import__("src.market_assistant.broker.engine", fromlist=["OrderRequest"]).OrderRequest(
        client_order_id=f"pb:{signal_id[:8]}", symbol=symbol, side="buy",
        quantity=qty, order_type="limit", limit_price=limit,
        decision_ts=f"{trade_date}T15:00:00+08:00"), trade_date)
    if order.status == "rejected":
        code = F.record_reject(conn, trade_date, symbol, STRATEGY_ID,
                               order.reject_reason, order.order_id)
        out["reason"] = code
        return out
    conn.execute("UPDATE paper_order SET signal_id=? WHERE order_id=?",
                 (signal_id, order.order_id))
    conn.commit()
    F.record_stage(conn, trade_date, symbol, STRATEGY_ID, "order",
                   ref_id=order.order_id)
    out["orders"] = 1
    return out


def record_fill_or_nofill(conn: sqlite3.Connection, trade_date: str,
                          symbol: str, engine, strategy_id: str = STRATEGY_ID) -> None:
    """EOD 对账时把当日该策略订单的成交/未成交落漏斗。"""
    for o in engine.account.orders.values():
        if o.symbol != symbol:
            continue
        if o.status == "filled" and o.filled_qty > 0:
            F.record_stage(conn, trade_date, symbol, strategy_id, "fill",
                           ref_id=o.order_id)
        elif o.status in ("canceled", "rejected"):
            F.record_reject(conn, trade_date, symbol, strategy_id,
                            o.reject_reason, o.order_id)
