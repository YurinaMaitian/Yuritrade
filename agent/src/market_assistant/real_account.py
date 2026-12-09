"""真实账户视图（v153 并轨）：对齐 v101 正主表 real_trade（消灭 v150 平行账本）。

- 确认语义：confirmed_at IS NOT NULL（表无 status 列，append-only）
- 持仓：从已确认成交实时聚合（与 spec §11 append-only 一致，不维护 real_position 影子表）
- 本金：system_metric(real_principal)，QQ/网页/API 三端可设"""
import json
import sqlite3
from datetime import datetime, timezone

from .db import audit

_DEFAULT_PRINCIPAL = "100000"


TRADE_DDL = """CREATE TABLE IF NOT EXISTS real_trade(
 trade_id TEXT PRIMARY KEY, account_id TEXT, symbol TEXT, side TEXT,
 quantity INTEGER, price TEXT, amount TEXT, fee TEXT, traded_date TEXT,
 confirmed_at TEXT, confirmed_by TEXT, source TEXT, created_at TEXT)"""


def ensure_trade_table(conn: sqlite3.Connection) -> None:
    """v153.1：real_trade 不在 db.py 核心 DDL（tradebot 在生产库建的）——
    任何环境（含测试 tmp 库）首次使用时幂等建表。"""
    conn.execute(TRADE_DDL)
    conn.commit()


def _has(conn: sqlite3.Connection, table: str) -> bool:
    try:
        conn.execute(f"SELECT 1 FROM {table} LIMIT 1")
        return True
    except sqlite3.Error:
        return False


def get_principal(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute(
            "SELECT value_json FROM system_metric WHERE name='real_principal' ORDER BY at DESC LIMIT 1").fetchone()
        if row:
            return str(json.loads(row[0] or "{}").get("principal", _DEFAULT_PRINCIPAL))
    except sqlite3.Error:
        pass
    return _DEFAULT_PRINCIPAL


def set_principal(conn: sqlite3.Connection, principal, actor: str = "user") -> str:
    p = str(principal)
    if not p.isdigit() or int(p) <= 0:
        raise ValueError("本金必须是正整数")
    # v157：PK 是 (name, at)，时间戳作 at 会让 OR REPLACE 永不命中——每次 set 插新行，
    # 而 get 无 ORDER BY 拿到的是首行（第一次设的值）。改为固定 at='default' 真单行 upsert。
    conn.execute("INSERT OR REPLACE INTO system_metric(name, at, value_json) VALUES(?,?,?)",
                 ("real_principal", "default",
                  json.dumps({"principal": p})))
    conn.commit()
    audit(conn, "real_principal_set", actor="real_account",
          detail={"principal": p, "by": actor})
    return p


def insert_trade(conn: sqlite3.Connection, ref: str, symbol: str, side: str,
                 quantity: int, price: str, executed_at: str, fee: str = "",
                 source: str = "qq") -> bool:
    """记账（待确认）：写正主表 real_trade，confirmed_at 留空。幂等 trade_id=ref。"""
    ensure_trade_table(conn)
    try:
        px = float(price)
        qty = int(quantity)
    except (TypeError, ValueError):
        return False
    try:
        conn.execute(
            "INSERT INTO real_trade(trade_id, account_id, symbol, side,"
            " quantity, price, amount, fee, traded_date, confirmed_at,"
            " confirmed_by, source, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,NULL,NULL,?,?)",
            (ref, "real", symbol, side, qty, price, round(px * qty, 3),
             fee or None, (executed_at or "")[:10], source,
             datetime.now(timezone.utc).isoformat()))
        conn.commit()
    except sqlite3.IntegrityError as exc:
        if "UNIQUE" in str(exc) or "PRIMARY" in str(exc):
            return False   # 仅重复主键视为"已存在"
        # v155.1：其他约束冲突（NOT NULL 等）携全 schema 巨响——
        # 不同部署的 real_trade 建表口径可能不同（confirmed_at NOT NULL 实案）
        _cols = [tuple(r) for r in conn.execute("PRAGMA table_info(real_trade)")]
        raise RuntimeError(
            f"real_trade 约束冲突: {exc} | 表结构(name,type,notnull,pk): {_cols}") from exc
    # v155：失败要巨响——非主键冲突的异常直接上抛（不再静默 False），
    # 存在性复核兜底（不依赖 rowcount）
    return conn.execute("SELECT 1 FROM real_trade WHERE trade_id=?",
                        (ref,)).fetchone() is not None


def confirm_trade(conn: sqlite3.Connection, ref: str, by: str = "qq") -> bool:
    """确认入账：填 confirmed_at（幂等——只确认未确认的）。"""
    ensure_trade_table(conn)
    conn.execute(
        "UPDATE real_trade SET confirmed_at=?, confirmed_by=?"
        " WHERE trade_id=? AND confirmed_at IS NULL",
        (datetime.now(timezone.utc).isoformat(), by, ref))
    conn.commit()
    row = conn.execute("SELECT confirmed_at IS NOT NULL FROM real_trade"
                       " WHERE trade_id=?", (ref,)).fetchone()
    return bool(row and row[0])


def _last_price(conn: sqlite3.Connection, sym: str):
    try:
        row = conn.execute(
            "SELECT close FROM minute_bar WHERE symbol=? AND is_final=1"
            " ORDER BY bar_end_ts DESC LIMIT 1", (sym,)).fetchone()
        return float(row["close"]) if row else None
    except (sqlite3.Error, TypeError):
        return None


def overview(conn: sqlite3.Connection) -> dict:
    principal = get_principal(conn)
    ensure_trade_table(conn)
    positions: dict = {}
    cash_flow = 0.0
    if True:
        rows = conn.execute(
            "SELECT symbol, side, quantity, price, fee FROM real_trade"
            " WHERE confirmed_at IS NOT NULL").fetchall()
        for r in rows:
            try:
                px = float(r["price"] or 0)
                qty = int(r["quantity"] or 0)
                fee = float(r["fee"] or 0)
            except (TypeError, ValueError):
                continue
            amt = px * qty
            pos = positions.setdefault(r["symbol"], {"quantity": 0, "cost": 0.0})
            if r["side"] == "buy":
                pos["quantity"] += qty
                pos["cost"] += amt + fee
                cash_flow -= (amt + fee)
            else:
                pos["quantity"] -= qty
                cash_flow += (amt - fee)
        positions = {s: p for s, p in positions.items() if p["quantity"] > 0}
    mv = 0.0
    out_pos = []
    for sym, p in positions.items():
        last = _last_price(conn, sym)
        val = (p["quantity"] * last) if last else None
        if val:
            mv += val
        out_pos.append({"symbol": sym, "quantity": p["quantity"],
                        "cost": round(p["cost"], 2), "last": last,
                        "value": round(val, 2) if val else None})
    cash = float(principal) + cash_flow
    return {"principal": principal, "cash": round(cash, 2),
            "market_value": round(mv, 2), "total_asset": round(cash + mv, 2),
            "positions": out_pos}
