"""账目持久化与重启恢复（规格 10.1 / PT-REC-001）。

落 assistant.db（迁移 v2 的六表）。恢复语义：按 paper_fill +
position_lot + account_ledger 重建内存账户；open 订单继续有效；
client_order_id 唯一约束保证"提交后响应丢失重试"不产生重复订单。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from decimal import Decimal
from typing import Optional

from ..db import open_db, utcnow
from .engine import D, Fill, LedgerEntry, Lot, Order, PaperAccount, q2


def _new_id() -> str:
    return str(uuid.uuid4())


def save_account(conn: sqlite3.Connection, account: PaperAccount, label: str = "forward") -> None:
    """全量快照账户（订单/成交/批次/账本）。测试与小规模前向账户适用。"""
    cur = conn.execute(
        "SELECT version FROM paper_account WHERE account_id = ?", (account.account_id,)
    ).fetchone()
    if cur is None:
        conn.execute(
            "INSERT INTO paper_account(account_id, label, initial_cash, cash, status, version, created_at)"
            " VALUES (?, ?, ?, ?, 'active', 1, ?)",
            (account.account_id, label, str(account.initial_cash), str(account.cash), utcnow()),
        )
    else:
        conn.execute(
            "UPDATE paper_account SET cash = ?, version = version + 1 WHERE account_id = ?",
            (str(account.cash), account.account_id),
        )
    # 订单（幂等 upsert）
    for o in account.orders.values():
        conn.execute(
            "INSERT INTO paper_order(order_id, client_order_id, account_id, signal_id, decision_id,"
            " symbol, side, order_type, quantity, limit_price, decision_ts, status,"
            " receive_seq, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(order_id) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at",
            (o.order_id, o.client_order_id, account.account_id, None, None, o.symbol, o.side,
             o.order_type, o.quantity, str(o.limit_price) if o.limit_price is not None else None,
             o.decision_ts, o.status, o.receive_seq, utcnow(), utcnow()),
        )
    # 成交
    known = {r[0] for r in conn.execute("SELECT fill_id FROM paper_fill WHERE account_id = ?",
                                       (account.account_id,))}
    for f in account.fills:
        if f.fill_id in known:
            continue
        conn.execute(
            "INSERT INTO paper_fill(fill_id, order_id, account_id, symbol, side, quantity,"
            " price, amount, fee, source_ts, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (f.fill_id, f.order_id, account.account_id, f.symbol, f.side, f.quantity,
             str(f.price), str(f.amount), str(f.fee), f.source_ts, utcnow()),
        )
    # 批次：清后重建（快照语义）
    conn.execute("DELETE FROM position_lot WHERE account_id = ?", (account.account_id,))
    for sym in account.lots._lots:
        for lot in account.lots.lots(sym):
            conn.execute(
                "INSERT INTO position_lot(lot_id, account_id, symbol, quantity, cost_price,"
                " acquired_date, source_order) VALUES (?,?,?,?,?,?,?)",
                (lot.lot_id, account.account_id, lot.symbol, lot.quantity,
                 str(lot.cost_price), lot.acquired_date, None),
            )
    # 账本：清后重建
    conn.execute("DELETE FROM account_ledger WHERE account_id = ?", (account.account_id,))
    for i, e in enumerate(account.ledger):
        conn.execute(
            "INSERT INTO account_ledger(entry_id, account_id, at, kind, amount, balance,"
            " detail_json) VALUES (?,?,?,?,?,?,?)",
            (f"{account.account_id}:{i}", account.account_id, utcnow(), e.kind,
             str(e.amount), str(e.balance), json.dumps(e.detail, ensure_ascii=False)),
        )
    conn.commit()


def load_account(conn: sqlite3.Connection, account_id: str) -> Optional[PaperAccount]:
    row = conn.execute(
        "SELECT initial_cash FROM paper_account WHERE account_id = ?", (account_id,)
    ).fetchone()
    if row is None:
        return None
    account = PaperAccount(account_id, Decimal(row["initial_cash"]))
    for r in conn.execute("SELECT * FROM paper_order WHERE account_id = ?", (account_id,)):
        o = Order(
            order_id=r["order_id"], client_order_id=r["client_order_id"], symbol=r["symbol"],
            side=r["side"], order_type=r["order_type"], quantity=r["quantity"],
            limit_price=Decimal(r["limit_price"]) if r["limit_price"] else None,
            decision_ts=r["decision_ts"], receive_seq=r["receive_seq"], status=r["status"],
        )
        account.orders[o.order_id] = o
        if o.status == "open":
            pass  # filled_qty 从成交重建
    for r in conn.execute("SELECT * FROM paper_fill WHERE account_id = ? ORDER BY created_at",
                          (account_id,)):
        f = Fill(r["fill_id"], r["order_id"], r["symbol"], r["side"], r["quantity"],
                 Decimal(r["price"]), Decimal(r["amount"]), Decimal(r["fee"]), r["source_ts"])
        account.fills.append(f)
        o = account.orders.get(f.order_id)
        if o is not None:
            o.filled_qty += f.quantity
            o.fee_total = q2(o.fee_total + f.fee)
            if o.remaining <= 0:
                o.status = "filled"
    for r in conn.execute("SELECT * FROM position_lot WHERE account_id = ?", (account_id,)):
        account.lots.add(Lot(r["lot_id"], r["symbol"], r["quantity"],
                             Decimal(r["cost_price"]), r["acquired_date"]))
    for r in conn.execute("SELECT * FROM account_ledger WHERE account_id = ? ORDER BY entry_id",
                          (account_id,)):
        account.ledger.append(LedgerEntry(r["kind"], Decimal(r["amount"]),
                                          Decimal(r["balance"]),
                                          json.loads(r["detail_json"])))
    # 运行时现金以账本重放为准（不信任快照列）
    cash = account.initial_cash
    for e in account.ledger:
        cash = q2(cash + e.amount)
    account.cash = cash
    return account
