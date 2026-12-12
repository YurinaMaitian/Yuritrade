"""opening_behavior_v1 盘中 runner —— forward_live 分钟级接线（v53）。

v48 交付了纯函数 scan() 与单元测试；本 runner 负责：
  1. 历史开盘桶量从 minute_bar(source='akshare_daily') 按 open_5m 桶聚合喂入 scan；
  2. 每标每日只评估一次（幂等：strategy_funnel_daily 当日已有记录则跳过）；
  3. direction=1 → feature_ready→setup→trigger→entry_plan→order 漏斗 + 限价单
     （当日有效，EOD 由 record_fill_or_nofill 了结）；
  4. direction=0（反向跳空）→ 只记 feature_ready/setup，观察不下单。

纪律（全部来自纯函数与规格，runner 不做额外判断）：
  - 数据不全不猜：日线 <15 根 / 历史开盘桶 <20 日直接跳过；
  - 09:45 检查点前 scan 返回 None（TECH-003：不用 09:45 之后的走势做判定）；
  - 信号完成所在 bar 不成交：撮合由 BrokerEngine bars_seen>=2 语义保证。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from decimal import Decimal
from typing import Optional

from .broker.engine import Bar, OrderRequest
from .entry_plan import create_plan, load_plan, zone_limit_price
from .playbook_runner import record_fill_or_nofill
from .db import utcnow
from .volume_anomaly import intraday_bucket
from . import funnel as F
from . import playbook_opening as opening

STRATEGY_ID = "opening_behavior_v1"
PLAYBOOK_ID = "opening_behavior_v1"
PLAYBOOK_VERSION = "v1"
HISTORY_DAYS = 20
NAV_TARGET_PCT = Decimal("0.05")
END_OF_DAY_VALID = "T14:55"
CONFIG_HASH = "opening_behavior_v1/v1"


def _daily_ctx(conn: sqlite3.Connection, symbol: str, day: str):
    """返回 (prev_close, atr14)。日线由 minute_bar(akshare_daily) 按日聚合。
    少于 15 个交易日返回 (None, None)——数据不全不猜。"""
    rows = conn.execute(
        "SELECT substr(bar_end_ts,1,10) d, MAX(high) h, MIN(low) l, MAX(close) c"
        " FROM minute_bar WHERE symbol=? AND source='akshare_daily'"
        " AND bar_end_ts < ?||'T00:00'"
        " GROUP BY d ORDER BY d DESC LIMIT 15",
        (symbol, day)).fetchall()
    if len(rows) < 15:
        return None, None
    prev_close = Decimal(str(rows[0]["c"]))
    trs = []
    for i in range(len(rows) - 1):
        h = Decimal(str(rows[i]["h"]))
        l = Decimal(str(rows[i]["l"]))
        pc = Decimal(str(rows[i + 1]["c"]))
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr = sum(trs[-14:]) / Decimal(14)
    return prev_close, atr


def _history_open_volumes(conn: sqlite3.Connection, symbol: str, day: str):
    """过去 HISTORY_DAYS 个交易日的 open_5m 桶总量（scan 需 >=20 日才判定 rvol）。"""
    # v79.3：并源 akshare_forward——实盘分钟历史含 09:31-09:35 开盘桶，
    # 开盘策略的 rvol 历史即刻可用（此前只查 akshare_daily 的 15:00 收盘行，开盘桶恒空）
    rows = conn.execute(
        "SELECT bar_end_ts, volume FROM minute_bar WHERE symbol=?"
        " AND source IN ('akshare_daily','akshare_forward')"
        " AND bar_end_ts < ?||'T00:00' ORDER BY bar_end_ts",
        (symbol, day)).fetchall()
    per_day = {}
    for r in rows:
        ts = r["bar_end_ts"]
        if intraday_bucket(ts) == "open_5m":
            per_day[ts[:10]] = per_day.get(ts[:10], Decimal(0)) + Decimal(str(r["volume"]))
    return [per_day[d] for d in sorted(per_day)][-HISTORY_DAYS:]


def _already_evaluated(conn: sqlite3.Connection, symbol: str, day: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM strategy_funnel_daily WHERE day=? AND symbol=? AND strategy_id=?",
        (day, symbol, STRATEGY_ID)).fetchone() is not None


def run_intraday(conn: sqlite3.Connection, engine, symbol: str, day: str,
                 now_iso: str, bars_today) -> Optional[dict]:
    """bars_today：当日该标的已收到的 bar（可含重复，内部按 source_ts 去重）。"""
    by_ts = {}
    for b in bars_today:
        by_ts[b.source_ts] = b
    bars = [by_ts[k] for k in sorted(by_ts)]
    if len(bars) < 3:
        return None
    if _already_evaluated(conn, symbol, day):
        return None
    prev_close, atr = _daily_ctx(conn, symbol, day)
    if prev_close is None:
        return None
    hist = _history_open_volumes(conn, symbol, day)
    today_high = max(Decimal(str(b.high)) for b in bars)
    sig = opening.scan(
        prev_close, Decimal(str(bars[0].open)),
        [(b.source_ts, Decimal(str(b.volume))) for b in bars],
        hist, today_high, atr, symbol, now_iso)
    if sig is None:
        return None
    F.record_stage(conn, day, symbol, STRATEGY_ID, "feature_ready")
    F.record_stage(conn, day, symbol, STRATEGY_ID, "setup")
    if sig.direction == 0:
        return {"action": "observe", "signal": sig}
    F.record_stage(conn, day, symbol, STRATEGY_ID, "trigger")
    signal_id = str(uuid.uuid4())
    feature_hash = hashlib.sha256(json.dumps({
        "symbol": symbol, "day": day, "prev_close": str(prev_close),
        "hist_n": len(hist)}, sort_keys=True).encode()).hexdigest()[:16]
    plan_id = create_plan(conn, signal_id, PLAYBOOK_ID, PLAYBOOK_VERSION, symbol,
                          "buy", sig.zone_lower, sig.zone_upper, sig.invalidation,
                          valid_until=day + END_OF_DAY_VALID,
                          feature_snapshot_hash=feature_hash,
                          config_hash=CONFIG_HASH)
    plan = load_plan(conn, plan_id)
    last = Decimal(str(bars[-1].close))
    limit = zone_limit_price(plan, "buy", last)
    nav = engine.account.reconcile({symbol: last})["nav"]
    lot = getattr(engine, "lot_size", None)
    lot = lot(symbol) if callable(lot) else 100
    qty = int(nav * NAV_TARGET_PCT / limit) // lot * lot
    if qty <= 0:
        F.record_stage(conn, day, symbol, STRATEGY_ID, "no_fill", reason="risk_rejected")
        return {"action": "rejected", "signal": sig}
    F.record_stage(conn, day, symbol, STRATEGY_ID, "entry_plan", ref_id=signal_id)
    order = engine.submit(OrderRequest(client_order_id=f"op:{signal_id[:8]}",
                                       symbol=symbol, side="buy", quantity=qty,
                                       order_type="limit", limit_price=limit,
                                       decision_ts=sig.trigger_ts),
                          trade_date=day)
    if getattr(order, "status", "") == "rejected":
        reason = _reject_reason_code(getattr(order, "reject_reason", ""))
        F.record_stage(conn, day, symbol, STRATEGY_ID, "no_fill", reason=reason)
        conn.commit()
        return {"action": "rejected", "signal": sig, "reason": order.reject_reason}
    # pipeline._link 同款：引擎订单内存态、收盘才落库——先占位插入带
    # signal_id 的行，后续 save_account upsert 只更新 status，不覆盖 signal_id。
    conn.execute(
        "INSERT OR IGNORE INTO paper_order(order_id, client_order_id, account_id,"
        " signal_id, decision_id, symbol, side, order_type, quantity, limit_price,"
        " decision_ts, status, receive_seq, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (order.order_id, order.client_order_id, engine.account.account_id,
         signal_id, None, order.symbol, order.side, order.order_type, order.quantity,
         str(order.limit_price) if order.limit_price is not None else None,
         order.decision_ts, order.status, order.receive_seq, utcnow(), utcnow()))
    conn.commit()
    F.record_stage(conn, day, symbol, STRATEGY_ID, "order", ref_id=signal_id)
    return {"action": "buy", "signal": sig, "order_id": order.order_id}


def _reject_reason_code(text: str) -> str:
    if "未知证券规则" in text:
        return "data_not_validated"
    if "T+1" in text:
        return "t1_not_sellable"
    if "公司行动" in text:
        return "suspended"
    return "risk_rejected"   # 数量不足一手等


def eod(conn: sqlite3.Connection, engine, symbol: str, day: str):
    """收盘对账：当日未成交流水记 no_fill（原因由撮合器状态给出）。"""
    record_fill_or_nofill(conn, day, symbol, engine, strategy_id=STRATEGY_ID)
