"""策略 runner 胶水层（规格 §8.7）：日线策略按各自周期接入，不塞 _playbook_day。

- 趋势突破/回撤企稳：日线周期——收盘后跑各自纯函数 scan 出信号，
  EntryPlan 落库 → 下一交易日开盘按 zone 限价挂单（与大阳同款的
  next_tradable 执行语义），Trader 审议可选。
- 各策略独立 paper 账户（§8.4 分账）：engines[strategy_id] 各持
  PaperAccount，信号/订单/净值互不混合。
- 支撑退出在 strategy_exit_monitor（分钟/收盘监听），不在本模块。

原因码走 §8.6.6 标准漏斗：feature_ready → setup → trigger →
entry_plan → order → fill/no_fill（F.record_stage）。
"""

from __future__ import annotations

import sqlite3
import uuid
from decimal import Decimal
from typing import Optional

from .broker.engine import BrokerEngine, OrderRequest
from .entry_plan import EntryPlan, create_plan, zone_limit_price
from .playbook_bigyang import DailyBar
from . import playbook_breakout as brk
from . import playbook_pullback as plb

STRATEGY_BREAKOUT = "trend_breakout_v1"
STRATEGY_PULLBACK = "pullback_reversion_v1"
STRATEGIES = (STRATEGY_BREAKOUT, STRATEGY_PULLBACK)


def ensure_strategy_engines(conn: sqlite3.Connection,
                            initial_cash: Decimal = Decimal("100000")
                            ) -> dict[str, BrokerEngine]:
    """为每个日线策略创建/复用独立 paper 账户与引擎（§8.4 独立账户）。"""
    from .broker.engine import PaperAccount
    engines: dict[str, Engine] = {}
    for sid in (STRATEGY_BREAKOUT, STRATEGY_PULLBACK):
        row = conn.execute(
            "SELECT account_id, cash FROM paper_account WHERE account_id = ?",
            (sid,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO paper_account(account_id, label, initial_cash,"
                " cash, created_at) VALUES (?,?,?,?,?)",
                (sid, f"strategy:{sid}", str(initial_cash), str(initial_cash),
                 _now()))
            conn.commit()
            cash = initial_cash
        else:
            cash = Decimal(str(row["cash"]))
        engines[sid] = BrokerEngine(PaperAccount(sid, cash))
    return engines


def _persist_engine(conn: sqlite3.Connection, engine: BrokerEngine) -> None:
    """全量快照（订单/成交/批次/账本）落库，重启可恢复（PT-REC-001）。"""
    from .broker.store import save_account
    save_account(conn, engine.account, label=f"strategy:{engine.account.account_id}")


def _to_bars(rows) -> list[DailyBar]:
    """pb_daily 行 (date, open, high, low, close, volume) → DailyBar。"""
    return [DailyBar(date=str(r[0]), open=Decimal(str(r[1])),
                     high=Decimal(str(r[2])), low=Decimal(str(r[3])),
                     close=Decimal(str(r[4])), volume=int(r[5])) for r in rows]


def _size_and_submit(conn, engine, strategy_id, trade_date, symbol, limit,
                     signal_id) -> str:
    """5% NAV 目标仓位、整手，限价单；返回标准原因码或 'ok'。"""
    from . import funnel as F
    nav = engine.account.reconcile({symbol: limit})["nav"]
    qty = int(nav * Decimal("0.05") / limit) // engine.lot_size * engine.lot_size
    if qty <= 0:
        F.record_stage(conn, trade_date, symbol, strategy_id, "no_fill",
                       "risk_rejected", signal_id)
        return "risk_rejected"
    order = engine.submit(OrderRequest(
        client_order_id=f"{strategy_id[:8]}:{signal_id[:8]}", symbol=symbol,
        side="buy", quantity=qty, order_type="limit", limit_price=limit,
        decision_ts=f"{trade_date}T15:00:00+08:00"), trade_date)
    conn.execute("UPDATE paper_order SET signal_id=? WHERE order_id=?",
                 (signal_id, order.order_id))
    conn.commit()
    if order.status == "rejected":
        return F.record_reject(conn, trade_date, symbol, strategy_id,
                               order.reject_reason, order.order_id)
    F.record_stage(conn, trade_date, symbol, strategy_id, "order",
                   ref_id=order.order_id)
    return "ok"


def _store_signal(conn, run_id, symbol, direction, strategy_id, reasoning):
    """确定性技术信号：挂在共享"系统技术源"父行下（FK 要求），
    真实出处记录在 reasoning 前缀的 strategy_id。"""
    sid = str(uuid.uuid4())
    conn.execute(
        "INSERT OR IGNORE INTO official_document(doc_id, source_id, source_url,"
        " sha256, path, content_type, published_at, title, fetched_at, dedup_key)"
        " VALUES ('tech:det', 'system', '', 'tech-det-v1', '', 'text/plain',"
        " '1970-01-01T00:00:00+00:00', '技术信号源（确定性策略）', ?, 'tech:det')",
        (_now(),))
    conn.execute(
        "INSERT OR IGNORE INTO document_event(event_id, doc_id, symbol,"
        " event_type, importance, half_life_minutes, title, published_at,"
        " created_at) VALUES ('ev:tech:det', 'tech:det', NULL, 'other', 'low',"
        " 240, '技术信号源', '1970-01-01T00:00:00+00:00', ?)", (_now(),))
    conn.execute(
        "INSERT INTO signal(signal_id, event_id, doc_id, run_id, symbol,"
        " direction, confidence, reasoning, model_env, status, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (sid, "ev:tech:det", "tech:det", run_id, symbol, direction, 1.0,
         f"[{strategy_id}] {reasoning}", "deterministic", "active", _now()))
    conn.commit()
    return sid


def signal_trigger_date(strategy_id: str, sig) -> str:
    """信号触发交易日（as-of 锚点）：突破=breakout_date，回撤=trigger_date。"""
    if strategy_id == STRATEGY_BREAKOUT:
        return sig.breakout_date
    return getattr(sig, "trigger_date", "")


def filter_asof(signals: list, day: str):
    """as-of 门控：只放行触发日==本批交易日的信号。返回 (fresh, skipped_n)。
    历史 trigger（63 天回填里的旧突破）属回放素材，不进实盘批。"""
    fresh = [s for s in signals if signal_trigger_date(STRATEGY_BREAKOUT, s) == day
             or signal_trigger_date(STRATEGY_PULLBACK, s) == day]
    return fresh, len(signals) - len(fresh)


def reason_text(strategy_id: str, sig) -> str:
    """v125 幂等键：strategy@trigger_date#feature_hash 前 8 位。"""
    return (f"{strategy_id} trigger @ {signal_trigger_date(strategy_id, sig)}"
            f"#{sig.feature_hash[:8]}")


def run_daily_strategies(conn: sqlite3.Connection,
                         engines: dict[str, BrokerEngine],
                         pb_daily: dict, pb_agg: dict, day: str,
                         next_open: Optional[Decimal], run_id: str, next_day: str = None) -> dict:
    """日线策略收盘批处理：突破 + 回撤企稳（§8.7 各自周期，独立账户）。

    pb_daily/pb_agg 与 _playbook_day 同构（原始日线行 + 当日聚合行）。
    返回 {strategy: {"signals": n, "orders": n}}。
    """
    from . import funnel as F
    out = {STRATEGY_BREAKOUT: {"signals": 0, "orders": 0},
           STRATEGY_PULLBACK: {"signals": 0, "orders": 0}}
    if next_open is None:
        return out                              # 无下一交易日：只出信号不下单
    for sym in pb_daily:
        hist = _to_bars(pb_daily[sym])
        if sym in pb_agg:
            a = pb_agg[sym]
            hist.append(DailyBar(date=day, open=Decimal(str(a[1])),
                                 high=Decimal(str(a[2])), low=Decimal(str(a[3])),
                                 close=Decimal(str(a[4])), volume=int(a[5])))
        F.record_stage(conn, day, sym, STRATEGY_BREAKOUT, "feature_ready")
        F.record_stage(conn, day, sym, STRATEGY_PULLBACK, "feature_ready")
        scans = ((STRATEGY_BREAKOUT, brk.scan(hist, sym)),
                 (STRATEGY_PULLBACK, plb.scan(hist, sym)))
        for _sid, _sigs in scans:
            _n = sum(1 for _s in _sigs
                     if signal_trigger_date(_sid, _s) != day)
            for _ in range(_n):
                F.record_stage(conn, day, sym, _sid, "stale_trigger_skipped")
        seen_syms: set = set()
        for strategy_id, signals in scans:
            n_skip = 0
            for sig in signals:
                tdate = signal_trigger_date(strategy_id, sig)
                if tdate != day:
                    # v125 as-of 门控：历史 trigger 属回放素材，不进实盘批
                    n_skip += 1
                    continue
                reason = reason_text(strategy_id, sig)
                # 注意：_store_signal 落库时会在 reason 前加 "[strategy_id] " 前缀，
                # 查重必须带前缀，否则永远查不到（v125 沙箱追踪实案）
                dup = conn.execute(
                    "SELECT signal_id FROM signal WHERE run_id=? AND symbol=?"
                    " AND reasoning=?", (run_id, sym, f"[{strategy_id}] {reason}")).fetchone()
                if dup:
                    # v125 幂等：批处理重跑（重启补跑等）不再重复出信号/单
                    F.record_stage(conn, day, sym, strategy_id,
                                   "duplicate_batch_run")
                    continue
                if sym in seen_syms:
                    # v125 同票收敛：每策略每日每票至多一个 setup
                    F.record_stage(conn, day, sym, strategy_id,
                                   "duplicate_same_symbol")
                    continue
                seen_syms.add(sym)
                out[strategy_id]["signals"] += 1
                direction = 1
                signal_id = _store_signal(conn, run_id, sym, direction,
                                          strategy_id, reason)
                F.record_stage(conn, day, sym, strategy_id, "trigger",
                               ref_id=signal_id)
                plan_id = create_plan(
                    conn, signal_id=signal_id,
                    playbook_id=strategy_id, playbook_version=sig.config_hash,
                    symbol=sym, side="buy",
                    zone_lower=sig.zone_lower, zone_upper=sig.zone_upper,
                    invalidation=sig.invalidation,
                    # v125：次日收盘前有效（next_open 挂单次日盘中执行；旧值出生即过期）
                    valid_until=f"{next_day or day}T23:59:59+08:00",
                    order_ttl_minutes=1140,  # v125：next_open 执行窗
                    feature_snapshot_hash=sig.feature_hash,
                    config_hash=sig.config_hash)
                F.record_stage(conn, day, sym, strategy_id, "entry_plan",
                               ref_id=plan_id)
                plan = EntryPlan(
                    entry_plan_id=plan_id, signal_id=signal_id,
                    playbook_id=strategy_id, playbook_version=sig.config_hash,
                    symbol=sym, side="buy", zone_lower=sig.zone_lower,
                    zone_upper=sig.zone_upper, invalidation=sig.invalidation,
                    valid_until=f"{next_day or day}T23:59:59+08:00",
                    order_ttl_minutes=1140,  # v125：next_open 执行窗（信号日15:00→次日10:00）
                    max_chase_pct=Decimal("0.002"),
                    feature_snapshot_hash=sig.feature_hash,
                    config_hash=sig.config_hash)
                limit = zone_limit_price(plan, "buy", next_open)
                res = _size_and_submit(conn, engines[strategy_id], strategy_id,
                                       day, sym, limit, signal_id)
                if res == "ok":
                    out[strategy_id]["orders"] += 1
    _persist_engine(conn, engines[STRATEGY_BREAKOUT])
    _persist_engine(conn, engines[STRATEGY_PULLBACK])
    return out


def _now() -> str:
    from .db import utcnow
    return utcnow()
