"""事件×候选碰撞扫描（v87，event_technical 前哨版，2026-12-08）。

教科书式的消息驱动定义：候选池里的票，名字/代码出现在当日快讯标题中 →
event_signal 落表 + EVENT_CANDIDATE_HIT 唤醒 + 审计。盘中每审议槽跑一遍，
INSERT OR IGNORE (symbol, discovery_id) 幂等。订单侧（EntryPlan 合同 §8.6）
为后续版本——今晚只"看见并记住"，不下单。
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone, timedelta

from .db import audit


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS event_signal(
        signal_id TEXT PRIMARY KEY,
        day TEXT, symbol TEXT, discovery_id TEXT,
        title TEXT, importance TEXT, candidate_rank INTEGER,
        status TEXT DEFAULT 'pending',   -- pending | consumed | expired
        created_at TEXT,
        UNIQUE(symbol, discovery_id))""")
    conn.commit()


def scan(conn: sqlite3.Connection, day: str = None, top: int = 50, engine=None) -> dict:
    ensure_tables(conn)
    if day is None:
        day = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    like = day + "%"
    items = conn.execute(
        "SELECT symbol, rank, note FROM candidate_list"
        " WHERE list_date=? AND source='nightly_screen' ORDER BY rank LIMIT ?",
        (day, top)).fetchall()
    hits = 0
    for it in items:
        code6 = (it["symbol"] or "").split(".")[0]
        try:
            name = (json.loads(it["note"] or "{}").get("name") or "").strip()
        except ValueError:
            name = ""
        if not code6:
            continue
        cond = "title LIKE ?"
        args = [f"%{code6}%"]
        if len(name) >= 2:
            cond += " OR title LIKE ?"
            args.append(f"%{name}%")
        try:
            rows = conn.execute(
                f"SELECT discovery_id, title, json_extract(triage,'$.importance') imp"
                f" FROM discovery_item WHERE retrieved_at LIKE ? AND ({cond})"
                f" AND (filter_flags IS NULL OR filter_flags NOT LIKE '%\"blocked\":1%')",
                [like] + args).fetchall()
        except sqlite3.Error:
            continue
        for r in rows:
            if r["imp"] not in ("high", "critical"):
                continue
            sid = str(uuid.uuid4())
            cur = conn.execute(
                "INSERT OR IGNORE INTO event_signal(signal_id, day, symbol, discovery_id,"
                " title, importance, candidate_rank, created_at) VALUES(?,?,?,?,?,?,?,?)",
                (sid, day, it["symbol"], r["discovery_id"], r["title"][:200], r["imp"],
                 it["rank"], datetime.now(timezone.utc).isoformat()))
            if cur.rowcount:
                hits += 1
                now_local = datetime.now(timezone(timedelta(hours=8))).isoformat()
                try:
                    from .market_watch import MarketWatcher, WakeEvent
                    MarketWatcher(conn, run_id="live").emit(WakeEvent(
                        it["symbol"], "event_react", "EVENT_CANDIDATE_HIT",
                        now_local[:16],
                        f"{it['symbol']}|event_react|EVENT_CANDIDATE_HIT|{r['discovery_id']}",
                        {"title": r["title"][:120], "rank": it["rank"],
                         "importance": r["imp"], "signal_id": sid}))
                except Exception:
                    pass
                # v92：critical 级 + 候选前 20 → 试走 event_technical_v1 入场（硬门控在 try_entry）
                if engine is not None and r["imp"] == "critical" and (it["rank"] or 99) <= 20:
                    try_entry(conn, engine, it["symbol"], now_local, sid)
                audit(conn, "event_candidate_hit", actor="event_react",
                      detail={"symbol": it["symbol"], "title": r["title"][:120],
                              "rank": it["rank"], "signal_id": sid})
    conn.commit()
    return {"hits": hits, "candidates_scanned": len(items)}

def try_entry(conn: sqlite3.Connection, engine, symbol: str, now_local: str,
              signal_id: str) -> Optional[str]:
    """event_technical_v1 最小安全版：命中信号的标的在满足硬门控时走现成
    EntryPlan→限价单机器（§8.6 合同：计划由确定性代码生成，LLM 无权改数）。

    硬门控：当日已有 minute bar + 21 日日线历史 + 区间有效 + 5% NAV 数量>0。
    任何一步不满足/异常 → 记审计返回 None，绝不勉强下单。"""
    from decimal import Decimal
    from .db import audit
    from .entry_plan import create_plan, load_plan, zone_limit_price
    from .broker.engine import OrderRequest
    from . import funnel as F
    day = now_local[:10]
    try:
        hist = conn.execute(
            "SELECT close, high, low FROM minute_bar WHERE symbol=? AND source='akshare_daily'"
            " AND substr(bar_end_ts,1,10)<=? ORDER BY bar_end_ts DESC LIMIT 21",
            (symbol, day)).fetchall()
        if len(hist) < 21:
            audit(conn, "event_entry_skip", actor="event_react",
                  detail={"symbol": symbol, "reason": "hist_short", "n": len(hist)})
            return None
        bars = conn.execute(
            "SELECT high, low, close FROM minute_bar WHERE symbol=? AND source='akshare_forward'"
            " AND substr(bar_end_ts,1,10)=? ORDER BY bar_end_ts DESC LIMIT 1",
            (symbol, day)).fetchone()
        if not bars:
            audit(conn, "event_entry_skip", actor="event_react",
                  detail={"symbol": symbol, "reason": "no_today_bar"})
            return None
        closes = [Decimal(str(r["close"])) for r in hist]
        highs = [Decimal(str(r["high"])) for r in hist[:15]]
        lows = [Decimal(str(r["low"])) for r in hist[:15]]
        atr = (max(highs) - min(lows)) / Decimal(14)
        last_low, last_high = Decimal(str(bars["low"])), Decimal(str(bars["high"]))
        last_close = Decimal(str(bars["close"]))
        zone_low, zone_high = last_low, min(last_high, last_close + atr / Decimal(2))
        if zone_high <= zone_low:
            audit(conn, "event_entry_skip", actor="event_react",
                  detail={"symbol": symbol, "reason": "bad_zone"})
            return None
        plan_id = create_plan(conn, signal_id, "event_technical_v1", "v1",
                              symbol, "buy", zone_low, zone_high,
                              invalidation=str(zone_low - atr),
                              valid_until=day + "T14:55",
                              feature_snapshot_hash="event_react_v1",
                              config_hash="event_technical_v1/tight_gate")
        plan = load_plan(conn, plan_id)
        limit = zone_limit_price(plan, "buy", last_close)
        nav = engine.account.reconcile({symbol: last_close})["nav"]
        lot = getattr(engine, "lot_size", None)
        lot = lot(symbol) if callable(lot) else 100
        qty = int(nav * Decimal("0.05") / limit) // lot * lot
        if qty <= 0:
            F.record_stage(conn, day, symbol, "event_technical_v1", "no_fill", "risk_rejected")
            return None
        F.record_stage(conn, day, symbol, "event_technical_v1", "feature_ready")
        F.record_stage(conn, day, symbol, "event_technical_v1", "setup")
        F.record_stage(conn, day, symbol, "event_technical_v1", "trigger", ref_id=signal_id)
        F.record_stage(conn, day, symbol, "event_technical_v1", "entry_plan", ref_id=signal_id)
        order = engine.submit(OrderRequest(
            client_order_id=f"ev:{signal_id[:12]}", symbol=symbol, side="buy",
            quantity=qty, order_type="limit", limit_price=limit,
            decision_ts=now_local), trade_date=day)
        if getattr(order, "status", "") == "rejected":
            F.record_stage(conn, day, symbol, "event_technical_v1", "no_fill", "risk_rejected")
            audit(conn, "event_entry_rejected", actor="event_react",
                  detail={"symbol": symbol, "reason": order.reject_reason[:120]})
            return None
        conn.execute(
            "INSERT OR IGNORE INTO paper_order(order_id, client_order_id, account_id,"
            " signal_id, decision_id, symbol, side, order_type, quantity, limit_price,"
            " decision_ts, status, receive_seq, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (order.order_id, order.client_order_id, engine.account.account_id,
             signal_id, None, order.symbol, order.side, order.order_type, order.quantity,
             str(order.limit_price) if order.limit_price is not None else None,
             order.decision_ts, order.status, order.receive_seq, now_local, now_local))
        conn.commit()
        F.record_stage(conn, day, symbol, "event_technical_v1", "order", ref_id=signal_id)
        audit(conn, "event_technical_order", actor="event_react",
              detail={"symbol": symbol, "qty": qty, "limit": str(limit),
                      "zone": f"{zone_low}-{zone_high}", "order_id": order.order_id})
        return order.order_id
    except Exception as exc:
        audit(conn, "event_entry_error", actor="event_react",
              detail={"symbol": symbol, "error": str(exc)[:160]})
        return None

def intraday_guard(conn: sqlite3.Connection, engine, symbol: str, bar_low) -> int:
    """v100 入场守卫：event_technical_v1 的 invalidation 价被盘中跌破 →
    撤掉该标的未成交买单（EntryPlan 失效的确定性执行；持仓卖出待有仓再接）。"""
    from decimal import Decimal
    from .db import audit
    try:
        rows = conn.execute(
            "SELECT entry_plan_id, invalidation_price_raw AS invalidation FROM entry_plan"
            " WHERE symbol=? AND playbook_id='event_technical_v1'"
            " ORDER BY created_at DESC LIMIT 3", (symbol,)).fetchall()
    except sqlite3.Error:
        return 0
    n = 0
    low = Decimal(str(bar_low))
    for r in rows:
        inv = r["invalidation"]
        if not inv:
            continue
        try:
            inv_d = Decimal(str(inv))
        except Exception:
            continue
        if low < inv_d:
            for o in list(engine.account.orders.values()):
                if o.symbol == symbol and o.side == "buy" and o.status == "open":
                    r = engine.cancel(o.client_order_id)   # cancel 按 client_order_id
                    if r is not None and r.status == "canceled":
                        n += 1
                        audit(conn, "event_guard_cancel", actor="event_react",
                              detail={"symbol": symbol, "order_id": o.order_id,
                                      "bar_low": str(low), "invalidation": str(inv_d)})
    return n

