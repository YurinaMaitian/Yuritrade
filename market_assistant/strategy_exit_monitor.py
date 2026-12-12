"""支撑退出监控（规格 §8.6.5）：按冻结版本监听持仓锚点，独立于买入路径。

- close 版：EOD 对每个持仓标的跑 `check_daily_break`，跌破 → 次日开盘
  卖出（下一可交易时点，不保证按支撑价成交）
- intraday 版：盘中已完成分钟 bar 跌破 → 下一分钟有效行情卖出
  （只接收 is_final bar，ORCH-001）
- 风险退出优先于新开买入（ORCH-008）；推送钩子复用 playbook_support_exit
  的 _maybe_notify_break（P0）
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from typing import Optional

from .broker.engine import BrokerEngine, OrderRequest
from .playbook_bigyang import DailyBar
from . import playbook_support_exit as sbe
from .playbook_support_exit import SupportExitParams

STRATEGY_EXIT = "support_break_exit_v1"


def _lots(engine: BrokerEngine):
    book = engine.account.lots
    return [l for lst in book._lots.values() for l in lst if l.quantity > 0]


def eod_close_break_check(conn: sqlite3.Connection, engines: dict[str, BrokerEngine],
                          pb_daily: dict, day: str, next_open: Optional[Decimal],
                          atr: Decimal = Decimal("0.5")) -> dict:
    """收盘版批量检查所有策略账户持仓（§8.6.5 close_break）。"""
    from . import funnel as F
    from .broker.store import save_account
    out = {"exits": 0}
    if next_open is None:
        return out
    for sid, engine in engines.items():
        for i, lot in enumerate(_lots(engine)):
            sym = lot.symbol
            if sym not in pb_daily:
                continue
            bars = [DailyBar(date=str(r[0]), open=Decimal(str(r[1])),
                             high=Decimal(str(r[2])), low=Decimal(str(r[3])),
                             close=Decimal(str(r[4])), volume=int(r[5]))
                    for r in pb_daily[sym]]
            anchor = (getattr(lot, "cost_price", None)
                      or Decimal(str(bars[-1].close)))
            sig = sbe.check_daily_break(bars, anchor, sym,
                                        SupportExitParams(version="close"), conn=conn)
            if sig is None:
                continue
            out["exits"] += 1
            sellable = engine.account.lots.available(sym, day)
            qty = min(lot.quantity, sellable)     # T+1 可卖数量约束
            if qty <= 0:
                F.record_stage(conn, day, sym, STRATEGY_EXIT, "no_fill",
                               "t1_not_sellable", f"{sid}:{lot.lot_id}")
                continue
            lid = getattr(lot, "lot_id", None) or f"{sym}:{i}"
            order = engine.submit(OrderRequest(
                client_order_id=f"exit:{sig.config_hash}:{lid}",
                symbol=sym, side="sell", quantity=qty, order_type="limit",
                limit_price=next_open,
                decision_ts=f"{day}T15:00:00+08:00"), day)
            F.record_stage(conn, day, sym, STRATEGY_EXIT, "order",
                           ref_id=order.order_id)
            conn.execute("UPDATE paper_order SET signal_id=? WHERE order_id=?",
                         (f"{STRATEGY_EXIT}:{sig.config_hash}", order.order_id))
            conn.commit()
        save_account(conn, engine.account, label=f"strategy:{sid}")
    return out


def intraday_break_check(engine: BrokerEngine, sym: str, anchor: Decimal,
                         atr: Decimal, done_bars: list, ts: str,
                         conn: sqlite3.Connection | None = None) -> bool:
    """盘中版：已完成分钟 bar 跌破支撑区 → 立即按 ts 价卖出（下一有效行情）。

    done_bars: [(ts, low, is_final), ...]，必须只含已完成 bar。
    返回是否发生退出。
    """
    p = SupportExitParams(version="intraday")
    sig = sbe.check_intraday_break(done_bars, anchor, atr, sym, p, conn=conn)
    if sig is None:
        return False
    sellable = engine.account.lots.available(sym, ts[:10])
    if sellable <= 0:
        return False                          # T+1 拦截（TECH-018）
    px = Decimal(str(done_bars[-1][1]))
    day = ts[:10]
    engine.submit(OrderRequest(
        client_order_id=f"exit-intra:{sym}:{ts[11:16]}",
        symbol=sym, side="sell", quantity=sellable, order_type="limit",
        limit_price=px, decision_ts=ts), day)
    return True
