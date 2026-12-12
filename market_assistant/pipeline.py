"""前向账户推进循环（规格 P3 / 10.1-10.4）。

signal → 保守订单（受 paper.* 统一实验参数约束）→ BrokerEngine 撮合
→ 收盘 NAV 快照 → 持久化。任何一步账目不一致都阻断当日推进。
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from typing import Optional

from .broker.engine import BrokerEngine, OrderRequest
from .config import AssistantConfig
from .db import audit, record_metric, utcnow


class LimitBlocked(Exception):
    """统一实验参数拦截（single_order/single_name/gross_exposure/daily_new_buy）。"""


def q2v(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"))


def _d(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))


class ForwardLoop:
    """把活跃信号转成保守限价单，并在收盘时快照 NAV。"""

    def __init__(self, conn: sqlite3.Connection, engine: BrokerEngine, cfg: AssistantConfig,
                 account_conn: Optional[sqlite3.Connection] = None):
        """conn=共享主库（事件/信号/审计）；account_conn=实验私有账户库
        （A3/§17 independent_database_per_run：订单/成交/净值只写私有库，
        展示用副本在收盘后同步回主库）。缺省同库（前向/测试路径）。"""
        self.conn = conn
        self.engine = engine
        self.cfg = cfg
        self.acct_conn = account_conn or conn

    # -- 限额 -------------------------------------------------------------

    def _nav(self, prices: dict[str, Decimal]) -> Decimal:
        return self.engine.account.reconcile(prices)["nav"]

    def _position_value(self, symbol: str, price: Decimal) -> Decimal:
        return _d(price) * self.engine.account.lots.total_qty(symbol)

    def check_buy_limits(self, symbol: str, price: Decimal, trade_date: str) -> Decimal:
        """返回允许的最大买入金额；超限抛 LimitBlocked。"""
        p = self.cfg.paper
        prices = {symbol: _d(price)}
        nav = self._nav(prices)
        cap = min(
            nav * _d(p.single_order_target_nav_pct),                 # 单笔
            nav * _d(p.single_name_max_nav_pct) - self._position_value(symbol, _d(price)),  # 单标的
            nav * _d(p.gross_exposure_max_nav_pct) - self._gross_exposure(prices),          # 总仓位
            nav * _d(p.daily_new_buy_max_nav_pct) - self._daily_new_buy(trade_date),        # 当日新开
        )
        if cap <= 0:
            raise LimitBlocked(f"限额拦截：{symbol} 无可新增买入额度")
        return cap

    def _gross_exposure(self, prices: dict[str, Decimal]) -> Decimal:
        total = Decimal("0")
        for sym in set(self.engine.account.lots._lots.keys()):
            qty = self.engine.account.lots.total_qty(sym)
            if qty and sym in prices:
                total += _d(prices[sym]) * qty
        return total

    def _daily_new_buy(self, trade_date: str) -> Decimal:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(CAST(f.amount AS REAL)),0) AS s FROM paper_fill f"
            " JOIN paper_order o ON f.order_id = o.order_id"
            " WHERE f.side='buy' AND f.created_at LIKE ?", (f"{trade_date}%",)).fetchone()
        return Decimal(str(row["s"]))

    # -- 信号 → 订单 --------------------------------------------------------

    def on_signal(self, signal_id: str, trade_date: str,
                  reference_price: Decimal,
                  decision_ts: Optional[str] = None,
                  chase_pct: Decimal = Decimal("0")) -> Optional[str]:
        """chase_pct：追价比例（买=ref*(1+p)，卖=ref*(1-p)），提高限价单成交率。
        上限受 max_chase_distance_atr 纪律约束的研究参数，实验内固定。"""
        """方向 +1 买入 / -1 卖出 / 0 不动作。返回 client_order_id 或 None。"""
        s = self.conn.execute("SELECT * FROM signal WHERE signal_id = ?",
                              (signal_id,)).fetchone()
        if s is None or s["status"] != "active":
            return None
        acct = self.engine.account
        px = _d(reference_price)
        if int(s["direction"]) > 0:
            cap = self.check_buy_limits(s["symbol"], px, trade_date)
            lot = self.engine.lot_size
            qty = int(cap / px) // lot * lot
            if qty <= 0:
                return None
            cid = f"sig:{signal_id}"
            plan_id = self._make_event_plan(signal_id, s["symbol"], "buy", px,
                                            chase_pct, trade_date)
            limit = self._plan_limit(plan_id, "buy", px, chase_pct)
            order = self.engine.submit(OrderRequest(
                client_order_id=cid, symbol=s["symbol"], side="buy", quantity=qty,
                order_type="limit", limit_price=limit,
                decision_ts=decision_ts or utcnow()), trade_date)
            self._link(order, signal_id)
            self._tag_decision(order, signal_id)
            return cid if order.status != "rejected" else None
        if int(s["direction"]) < 0:
            sellable = acct.lots.available(s["symbol"], trade_date)
            if sellable <= 0:
                return None
            cid = f"sig:{signal_id}"
            plan_id = self._make_event_plan(signal_id, s["symbol"], "sell", px,
                                            chase_pct, trade_date)
            limit = self._plan_limit(plan_id, "sell", px, chase_pct)
            order = self.engine.submit(OrderRequest(
                client_order_id=cid, symbol=s["symbol"], side="sell", quantity=sellable,
                order_type="limit", limit_price=limit,
                decision_ts=decision_ts or utcnow()), trade_date)
            self._link(order, signal_id)
            self._tag_decision(order, signal_id)
            return cid if order.status != "rejected" else None
        return None

    def _make_event_plan(self, signal_id: str, symbol: str, side: str,
                         ref_price: Decimal, chase_pct: Decimal, trade_date: str) -> str:
        """event_v1 注册 Playbook 的确定性入场区间（指令 #12：数值只能代码生成）。"""
        from .entry_plan import create_plan
        spread = chase_pct if chase_pct > 0 else Decimal("0.002")
        if side == "buy":
            lo = q2v(ref_price * (Decimal(1) - 2 * spread))
            hi = q2v(ref_price * (Decimal(1) + spread))
        else:
            lo = q2v(ref_price * (Decimal(1) - spread))
            hi = q2v(ref_price * (Decimal(1) + 2 * spread))
        return create_plan(
            self.conn, signal_id=signal_id, playbook_id="event_v1",
            playbook_version="v1", symbol=symbol, side=side,
            zone_lower=lo, zone_upper=hi, invalidation=None,
            valid_until=f"{trade_date}T15:30:00+08:00",
            feature_snapshot_hash=f"evt:{signal_id[:12]}",
            config_hash="event_v1:chase2/1",
            order_ttl_minutes=int(self.engine.order_ttl_minutes),
            max_chase_pct=spread)

    def _plan_limit(self, plan_id: str, side: str, ref_price: Decimal,
                    chase_pct: Decimal) -> Decimal:
        from .entry_plan import load_plan, zone_limit_price
        plan = load_plan(self.conn, plan_id)
        base = (ref_price * (Decimal(1) + chase_pct) if side == "buy"
                else ref_price * (Decimal(1) - chase_pct))
        return zone_limit_price(plan, side, q2v(base))

    def _tag_decision(self, order, signal_id: str) -> None:
        """A4：订单必须关联 decision_id（§10.6）。"""
        if order.status != "rejected":
            self.acct_conn.execute("UPDATE paper_order SET decision_id=? WHERE order_id=?",
                                   (f"dec:{signal_id[:12]}", order.order_id))
            self.acct_conn.commit()

    def _link(self, order, signal_id: str) -> None:
        if order.status == "rejected":
            return
        # 引擎订单在内存中、收盘才落库：先占位插入带 signal_id 的行，
        # save_account 的 upsert 只更新 status/updated_at，不覆盖 signal_id。
        self.acct_conn.execute(
            "INSERT OR IGNORE INTO paper_order(order_id, client_order_id, account_id,"
            " signal_id, decision_id, symbol, side, order_type, quantity, limit_price,"
            " decision_ts, status, receive_seq, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (order.order_id, order.client_order_id, self.engine.account.account_id,
             signal_id, None, order.symbol, order.side, order.order_type, order.quantity,
             str(order.limit_price) if order.limit_price is not None else None,
             order.decision_ts, order.status, order.receive_seq, utcnow(), utcnow()))
        self.conn.commit()

    # -- 收盘 ---------------------------------------------------------------

    def end_of_day(self, trade_date: str, prices: dict[str, Decimal]) -> dict:
        """NAV 快照 + 独立对账；不一致则阻断并审计。"""
        rec = self.engine.account.reconcile({k: _d(v) for k, v in prices.items()})
        if not rec["cash_ok"]:
            audit(self.conn, "eod_blocked_cash_mismatch", detail={"date": trade_date})
            raise ArithmeticError("收盘对账失败：现金不一致，当日推进阻断")
        self.acct_conn.execute(
            "INSERT OR REPLACE INTO nav_snapshot(account_id, at, nav, cash,"
            " positions_value, incomplete) VALUES (?,?,?,?,?,?)",
            (self.engine.account.account_id, trade_date, str(rec["nav"]),
             str(rec["cash"]), str(rec["positions_value"]),
             1 if rec["valuation_incomplete"] else 0))
        self.acct_conn.commit()
        from .broker.store import save_account
        save_account(self.acct_conn, self.engine.account)
        record_metric(self.conn, "eod_nav", {"date": trade_date, "nav": str(rec["nav"])})
        return rec

    # -- 查询（网页数据面） --------------------------------------------------

    def open_orders(self) -> list[dict]:
        return [{"client_order_id": o.client_order_id, "symbol": o.symbol, "side": o.side,
                 "quantity": o.quantity, "filled_qty": o.filled_qty, "status": o.status,
                 "signal_id": self._signal_of(o)} for o in self.engine.account.orders.values()
                if o.status in ("open", "partial")]

    def _signal_of(self, order) -> Optional[str]:
        row = self.conn.execute("SELECT signal_id FROM paper_order WHERE order_id = ?",
                                (order.order_id,)).fetchone()
        return row["signal_id"] if row else None

    def positions(self, prices: dict[str, Decimal]) -> list[dict]:
        out = []
        for sym in set(self.engine.account.lots._lots.keys()):
            qty = self.engine.account.lots.total_qty(sym)
            if qty <= 0:
                continue
            lots = self.engine.account.lots.lots(sym)
            px = prices.get(sym)
            out.append({
                "symbol": sym, "quantity": qty,
                "cost_price": str(lots[0].cost_price) if lots else None,
                "market_value": str(_d(px) * qty) if px is not None else None,
                "sellable_today": self.engine.account.lots.available(sym, utcnow()[:10]),
            })
        return out
