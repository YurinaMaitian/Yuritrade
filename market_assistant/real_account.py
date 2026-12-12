"""真实账户视图（v153 并轨）：对齐 v101 正主表 real_trade（消灭 v150 平行账本）。

- 确认语义：confirmed_at IS NOT NULL（表无 status 列，append-only）
- 持仓：从已确认成交实时聚合（与 spec §11 append-only 一致，不维护 real_position 影子表）
- 本金：system_metric(real_principal)，QQ/网页/API 三端可设"""
import json
import sqlite3
from datetime import datetime, timezone

from .db import audit, utcnow
from decimal import Decimal

_DEFAULT_PRINCIPAL = "100000"


from .real_trade_ddl import REAL_TRADE_DDL as TRADE_DDL  # v160：唯一权威在 real_trade_ddl.py



def real_nav_curve(conn: sqlite3.Connection, days_back: int = 260) -> list:
    """v185：真实账户 NAV 曲线（从 live_workbench 迁入——overview 内嵌消费，
    消灭 /live/real-nav 独立路由的手动补丁故障模式）。本金+现金流水+持仓按日重估，
    逐日一点，首笔成交日→昨天；纯确定性，LLM 不碰。"""
    ensure_trade_table(conn)
    _ensure_col_superseded(conn)
    principal = float(get_principal(conn) or 100000)
    trades = conn.execute(
        "SELECT symbol, side, quantity, price, fee, traded_date FROM real_trade"
        " WHERE confirmed_at IS NOT NULL AND superseded_by IS NULL ORDER BY traded_date").fetchall()
    if not trades:
        return []
    closes = {}
    for sym in sorted({r["symbol"] for r in trades}):
        closes[sym] = {row[0][:10]: float(row[1]) for row in conn.execute(
            "SELECT bar_end_ts, close FROM minute_bar"
            " WHERE symbol=? AND source='akshare_daily'", (sym,)).fetchall()}
    cal = sorted({d for m in closes.values() for d in m})
    first = trades[0]["traded_date"]
    today = utcnow()[:10]
    days = [d for d in cal if first <= d < today][-days_back:]
    out = []
    for d in days:
        cf = Decimal("0"); pos = {}
        for r in trades:
            if r["traded_date"] > d:
                break
            fs = str(r["fee"] if r["fee"] not in (None, "") else 0)
            try:
                fee = Decimal(fs)
            except Exception:
                fee = Decimal(0)
            amt = Decimal(str(r["price"])) * int(r["quantity"])
            if r["side"] == "buy":
                cf -= (amt + fee)
                pos[r["symbol"]] = pos.get(r["symbol"], 0) + int(r["quantity"])
            else:
                cf += (amt - fee)
                pos[r["symbol"]] = pos.get(r["symbol"], 0) - int(r["quantity"])
        mv = Decimal("0")
        for sym, qty in pos.items():
            if qty > 0 and d in closes[sym]:
                mv += Decimal(str(closes[sym][d])) * qty
        nav = Decimal(str(principal)) + cf + mv
        out.append({"day": d, "nav": str(round(nav, 2))})
    return out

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
             # v179：fee "" 哨兵（严格 DDL 兼容）——v172b 行尾注释吞绑定的同款事故第三次，
             # 注释必须独占一行；以下三元素各占一行且逗号齐全（AST 11=11 已焊死校验）
             fee if fee is not None else "",
             (executed_at or "")[:10], source,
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
    """确认入账：填 confirmed_at。返回【本次是否完成确认】——v161 语义修正：
    旧实现返回"当前是否已确认"，重复确认永远 True，拒绝分支死代码（v136 实案）。
    rowcount=0 = 不存在或已确认，均拒绝。"""
    ensure_trade_table(conn)
    cur = conn.execute(
        "UPDATE real_trade SET confirmed_at=?, confirmed_by=?"
        " WHERE trade_id=? AND confirmed_at IS NULL",
        (datetime.now(timezone.utc).isoformat(), by, ref))
    conn.commit()
    return cur.rowcount > 0


def _ensure_col_superseded(conn: sqlite3.Connection) -> None:
    """v203：幂等添加 superseded_by 列（冲正链；老库 ALTER，新库走 real_trade_ddl 权威）。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(real_trade)")}
    if "superseded_by" not in cols:
        conn.execute("ALTER TABLE real_trade ADD COLUMN superseded_by TEXT")
        conn.commit()


def correct_trade(conn: sqlite3.Connection, old_id: str, corrected: dict,
                  actor: str = "web", reason: str = "") -> str | None:
    """v203：成交更正（spec §11.5 追加式冲正）。
    原记录保留并挂 superseded_by；新行出生即 confirmed（用户在网页确认更正
    数值即对真值的断言）。可更正 quantity/price/fee/traded_date；symbol/side
    必须与原始记录一致（换标的不属于更正——边界诚实记录）。仅 confirmed 行
    可冲正；重复冲正/未确认/标的方向不符/数值非法一律返回 None（调用方转
    400，不静默）。
    """
    import uuid as _uuid
    ensure_trade_table(conn)
    _ensure_col_superseded(conn)
    row = conn.execute("SELECT * FROM real_trade WHERE trade_id=?", (old_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    if d.get("superseded_by"):
        return None
    if not d.get("confirmed_at"):
        return None
    symbol = str(corrected.get("symbol") or d["symbol"])
    side = str(corrected.get("side") or d["side"])
    if symbol != d["symbol"] or side != d["side"]:
        return None
    try:
        qty = int(corrected["quantity"])
        px = float(corrected["price"])
        if qty <= 0 or px <= 0:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    fee = corrected.get("fee", d.get("fee"))
    fee = "" if fee is None else str(fee)
    tdate = str(corrected.get("traded_date") or d["traded_date"])[:10]
    new_id = f"{old_id}#c{_uuid.uuid4().hex[:8]}"
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT INTO real_trade(trade_id, account_id, symbol, side, quantity,"
        " price, amount, fee, traded_date, confirmed_at, confirmed_by, source,"
        " created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (new_id, d.get("account_id") or "real", symbol, side, qty,
         str(corrected["price"]), str(round(px * qty, 3)), fee, tdate,
         now, actor, "correction", now))
    conn.execute("UPDATE real_trade SET superseded_by=? WHERE trade_id=?",
                 (new_id, old_id))
    conn.commit()
    audit(conn, "trade_corrected", actor="real_account",
          detail={"old_id": old_id, "new_id": new_id, "by": actor,
                  "reason": str(reason)[:200],
                  "from": {"quantity": d["quantity"], "price": d["price"],
                           "fee": d.get("fee"), "traded_date": d["traded_date"]},
                  "to": {"quantity": qty, "price": str(corrected["price"]),
                         "fee": fee, "traded_date": tdate}})
    conn.commit()
    return new_id

def _last_price(conn: sqlite3.Connection, sym: str):
    try:
        # v235：估值取最新 bar（含形成中）——is_final 只约束回放信号完整性，
        # 盘中估值用最近一笔快照价才实时；旧口径导致真实盈亏永远停在昨日
        row = conn.execute(
            "SELECT close FROM minute_bar WHERE symbol=?"
            " ORDER BY bar_end_ts DESC LIMIT 1", (sym,)).fetchone()
        return float(row["close"]) if row else None
    except (sqlite3.Error, TypeError):
        return None


def _first_buy_date(conn: sqlite3.Connection, symbol: str):
    row = conn.execute(
        "SELECT MIN(traded_date) FROM real_trade"
        " WHERE symbol=? AND side='buy' AND confirmed_at IS NOT NULL AND superseded_by IS NULL",
        (symbol,)).fetchone()
    return row[0] if row else None

def overview(conn: sqlite3.Connection) -> dict:
    principal = get_principal(conn)
    ensure_trade_table(conn)
    _ensure_col_superseded(conn)
    positions: dict = {}
    cash_flow = 0.0
    if True:
        rows = conn.execute(
            "SELECT symbol, side, quantity, price, fee FROM real_trade"
            " WHERE confirmed_at IS NOT NULL AND superseded_by IS NULL").fetchall()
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
                # v170：卖出冲减成本（摊薄成本口径：净投入=买入总额-卖出总额+费用），
                # 此前只减数量不减成本 → 卖飞后 avg_cost 虚高（1615/1000 实案）
                pos["cost"] -= (amt - fee)
                cash_flow += (amt - fee)
        positions = {s: p for s, p in positions.items() if p["quantity"] > 0}
    mv = 0.0
    out_pos = []
    for sym, p in positions.items():
        last = _last_price(conn, sym)
        val = (p["quantity"] * last) if last else None
        if val:
            mv += val
        _nm = conn.execute("SELECT name FROM instrument WHERE symbol=?", (sym,)).fetchone()
        out_pos.append({"symbol": sym, "name": (_nm[0] if _nm and _nm[0] else sym.split(".")[0]), "quantity": p["quantity"],
                        "cost": round(p["cost"], 2),
                        # v170：前端字段契约（此前输出 cost 总数，前端读 avg_cost 单价 → "—"）
                        "avg_cost": round(p["cost"] / p["quantity"], 4) if p["quantity"] else None,
                        "first_buy_date": _first_buy_date(conn, sym),
                        "last": last,
                        "value": round(val, 2) if val else None})
    cash = float(principal) + cash_flow
    trades = [{"symbol": r["symbol"], "name": (conn.execute("SELECT name FROM instrument WHERE symbol=?", (r["symbol"],)).fetchone() or [r["symbol"].split(".")[0]])[0] or r["symbol"].split(".")[0], "trade_id": r["trade_id"], "side": r["side"], "quantity": r["quantity"],
               "price": r["price"], "traded_date": r["traded_date"]}
              for r in conn.execute(
                  "SELECT trade_id, symbol, side, quantity, price, traded_date FROM real_trade"
                  " WHERE confirmed_at IS NOT NULL AND superseded_by IS NULL"
                  " ORDER BY created_at DESC LIMIT 20")]
    return {"principal": principal, "cash": round(cash, 2),
            "market_value": round(mv, 2), "total_asset": round(cash + mv, 2),
            "positions": out_pos, "trades": trades,
            "nav_curve": real_nav_curve(conn)}
