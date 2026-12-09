"""真实账户视图（v150）：本金设置 + 持仓/现金聚合。

本金存 system_metric(real_principal)（QQ/网页可设，默认 100000）；
持仓与现金从 real_trade_report(confirmed) 实时聚合——真实账户没有独立账本表，
成交记录是唯一事实源（spec §11 append-only）。"""
import sqlite3
from datetime import datetime, timezone

from .db import audit

_DEFAULT_PRINCIPAL = "100000"


def get_principal(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute(
            "SELECT value_json FROM system_metric WHERE name='real_principal'"
        ).fetchone()
        if row:
            import json
            return str(json.loads(row[0] or "{}").get("principal", _DEFAULT_PRINCIPAL))
    except sqlite3.Error:
        pass
    return _DEFAULT_PRINCIPAL


def set_principal(conn: sqlite3.Connection, principal,
                  actor: str = "user") -> str:
    import json
    p = str(principal)
    if not p.isdigit() or int(p) <= 0:
        raise ValueError("本金必须是正整数")
    conn.execute(
        "INSERT OR REPLACE INTO system_metric(name, at, value_json) VALUES(?,?,?)",
        ("real_principal", datetime.now(timezone.utc).isoformat(),
         json.dumps({"principal": p})))
    conn.commit()
    audit(conn, "real_principal_set", actor="real_account",
          detail={"principal": p, "by": actor})
    return p


def overview(conn: sqlite3.Connection) -> dict:
    """principal/cash/positions 聚合。confirmed 成交才入账。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(real_trade_report)")]
    principal = get_principal(conn)
    positions: dict = {}
    cash_flow = 0.0
    if "status" in cols:
        rows = conn.execute(
            "SELECT symbol, side, quantity, price, fee FROM real_trade_report"
            " WHERE status='confirmed'").fetchall()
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
        last = None
        try:
            row = conn.execute(
                "SELECT close FROM minute_bar WHERE symbol=? AND is_final=1"
                " ORDER BY bar_end_ts DESC LIMIT 1", (sym,)).fetchone()
            last = float(row["close"]) if row else None
        except (sqlite3.Error, TypeError):
            pass
        val = (p["quantity"] * last) if last else None
        if val:
            mv += val
        out_pos.append({"symbol": sym, "quantity": p["quantity"],
                        "cost": round(p["cost"], 2), "last": last,
                        "value": round(val, 2) if val else None})
    cash = float(principal) + cash_flow
    return {"principal": principal, "cash": round(cash, 2),
            "market_value": round(mv, 2),
            "total_asset": round(cash + mv, 2), "positions": out_pos}
