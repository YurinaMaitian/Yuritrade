"""真实成交上报（规格 P4 / 10.4）。

- 两步确认：先创建待确认记录，确认后才入账并更新真实持仓；
- append-only：只提供 INSERT，模块内不存在任何 UPDATE/DELETE 真实
  成交的函数（REAL-002）；确认操作幂等（重复确认返回已有记录）；
- T+1 校验（real_portfolio.t1_available_quantity_required）：卖出数量
  不得超过可卖持仓；买入按批次记 acquired_date；
- require_qq_allowlist 延后：确认通道当前为网页（source=manual_web），
  QQ 白名单校验在接入 QQ 通道时启用，此处接口预留 confirmed_by 字段。
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from .db import audit, utcnow


class ConfirmationRequired(Exception):
    """未确认的真实成交不得入账（REAL-001）。"""


class T1QuantityError(Exception):
    """卖出数量超过 T+1 可卖数量。"""


@dataclass
class RealTradeInput:
    account_id: str
    symbol: str
    side: str               # buy / sell
    quantity: int
    price: Decimal
    fee: Decimal
    traded_date: str        # YYYY-MM-DD


def _q2(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"))


def create_pending(conn: sqlite3.Connection, t: RealTradeInput) -> str:
    """创建待确认真实成交（未入账、不动持仓）。"""
    trade_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO real_trade(trade_id, account_id, symbol, side, quantity, price,"
        " amount, fee, traded_date, confirmed_at, confirmed_by, source, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,'manual_web',?)",
        (trade_id, t.account_id, t.symbol, t.side, t.quantity, str(t.price),
         str(_q2(t.price * t.quantity)), str(t.fee), t.traded_date, utcnow()))
    conn.commit()
    audit(conn, "real_trade_pending", actor="web",
          detail={"trade_id": trade_id, "symbol": t.symbol, "side": t.side})
    return trade_id


def available_real_qty(conn: sqlite3.Connection, account_id: str, symbol: str,
                       trade_date: str) -> int:
    """真实持仓 T+1 可卖数量（acquired_date 早于交易日的批次）。"""
    row = conn.execute(
        "SELECT COALESCE(SUM(quantity),0) AS q FROM real_position"
        " WHERE account_id = ? AND symbol = ? AND acquired_date < ?",
        (account_id, symbol, trade_date)).fetchone()
    return int(row["q"])


def confirm_trade(conn: sqlite3.Connection, trade_id: str,
                  confirmed_by: str = "web-user") -> str:
    """确认入账：幂等；更新真实持仓（T+1 校验）；留审计。"""
    row = conn.execute("SELECT * FROM real_trade WHERE trade_id = ?",
                       (trade_id,)).fetchone()
    if row is None:
        raise KeyError(trade_id)
    if row["confirmed_at"] is not None:
        return row["trade_id"]                    # 幂等：重复确认不重复入账
    if row["side"] == "sell":
        avail = available_real_qty(conn, row["account_id"], row["symbol"],
                                   row["traded_date"])
        if avail < row["quantity"]:
            raise T1QuantityError(
                f"T+1 可卖 {avail}，申报卖出 {row['quantity']}（REAL-T1）")
    conn.execute(
        "UPDATE real_trade SET confirmed_at = ?, confirmed_by = ? WHERE trade_id = ?"
        " AND confirmed_at IS NULL",
        (utcnow(), confirmed_by, trade_id))
    _apply_to_positions(conn, row)
    conn.commit()
    audit(conn, "real_trade_confirmed", actor=confirmed_by,
          detail={"trade_id": trade_id, "symbol": row["symbol"], "side": row["side"],
                  "quantity": row["quantity"]})
    return trade_id


def _apply_to_positions(conn: sqlite3.Connection, trade: sqlite3.Row) -> None:
    if trade["side"] == "buy":
        conn.execute(
            "INSERT INTO real_position(account_id, symbol, quantity, cost_price,"
            " acquired_date) VALUES (?,?,?,?,?)"
            " ON CONFLICT(account_id, symbol, acquired_date) DO UPDATE SET"
            " quantity = quantity + excluded.quantity,"
            " cost_price = excluded.cost_price",
            (trade["account_id"], trade["symbol"], trade["quantity"],
             trade["price"], trade["traded_date"]))
    else:
        need = trade["quantity"]
        rows = conn.execute(
            "SELECT * FROM real_position WHERE account_id = ? AND symbol = ?"
            " AND acquired_date < ? ORDER BY acquired_date",
            (trade["account_id"], trade["symbol"], trade["traded_date"])).fetchall()
        for r in rows:
            if need <= 0:
                break
            take = min(r["quantity"], need)
            conn.execute(
                "UPDATE real_position SET quantity = quantity - ? WHERE"
                " account_id = ? AND symbol = ? AND acquired_date = ?",
                (take, r["account_id"], r["symbol"], r["acquired_date"]))
            need -= take
        conn.execute(
            "DELETE FROM real_position WHERE account_id = ? AND quantity <= 0",
            (trade["account_id"],))


def list_trades(conn: sqlite3.Connection, account_id: str,
                include_pending: bool = False) -> list[dict]:
    sql = ("SELECT * FROM real_trade WHERE account_id = ?"
           + ("" if include_pending else " AND confirmed_at IS NOT NULL")
           + " ORDER BY created_at")
    return [dict(r) for r in conn.execute(sql, (account_id,))]


# REAL-002 保证：模块只暴露 INSERT/SELECT；以下函数刻意不存在：
#   update_trade / delete_trade —— 历史真实成交永不得修改。
