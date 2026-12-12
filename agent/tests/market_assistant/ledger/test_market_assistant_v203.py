"""v203/v204：成交更正（spec §11.5 追加式冲正 / superseded_by 五处过滤 / T+1 可卖重算）。

v204 热修：夹具补 instrument 表（overview 查持仓名）；nav 断言显式 float()
（nav 字段库内为 TEXT，与既有 NAV 管线一致，非缺陷）。
"""
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import db as madb
from market_assistant import flash_alert, real_account


@pytest.fixture()
def conn(tmp_path):
    c = madb.open_db(tmp_path / "assistant.db")
    c.row_factory = sqlite3.Row
    # v204：overview 查持仓名依赖 instrument（生产库由播种建表，临时库自建）
    c.execute("CREATE TABLE IF NOT EXISTS instrument("
              " symbol TEXT PRIMARY KEY, code6 TEXT, name TEXT, exchange TEXT,"
              " is_etf INTEGER, is_st INTEGER, list_status TEXT)")
    c.commit()
    yield c
    c.close()


def _fill(conn, qty=10000, price="10.0", fee="5", tdate="2026-12-09", confirm=True):
    ref = f"R{qty}-{price}-{tdate}"
    assert real_account.insert_trade(
        conn, ref, "600176.SH", "buy", qty, price,
        f"{tdate}T09:35:00", fee=fee) is True
    if confirm:
        assert real_account.confirm_trade(conn, ref) is True
    return ref


def test_correct_flow_net_cost_audit(conn):
    ref = _fill(conn)
    new_id = real_account.correct_trade(
        conn, ref, {"quantity": 1000, "price": "10.0", "fee": "5"},
        reason="手滑多报两个零")
    assert new_id and new_id.startswith(ref + "#c")
    ov = real_account.overview(conn)
    p = next(x for x in ov["positions"] if x["symbol"] == "600176.SH")
    assert p["quantity"] == 1000
    assert abs(p["cost"] - 10005.0) < 0.01
    assert [t["trade_id"] for t in ov["trades"]] == [new_id]
    old = conn.execute(
        "SELECT superseded_by FROM real_trade WHERE trade_id=?",
        (ref,)).fetchone()
    assert old["superseded_by"] == new_id
    n_all = conn.execute("SELECT COUNT(*) n FROM real_trade").fetchone()
    assert n_all["n"] == 2
    n_audit = conn.execute(
        "SELECT COUNT(*) n FROM audit_log WHERE action='trade_corrected'").fetchone()
    assert n_audit["n"] == 1


def test_reject_double_correct(conn):
    ref = _fill(conn)
    new_id = real_account.correct_trade(conn, ref, {"quantity": 1000, "price": "10.0"})
    assert real_account.correct_trade(conn, ref, {"quantity": 500, "price": "10.0"}) is None
    assert real_account.correct_trade(conn, new_id, {"quantity": 500, "price": "10.0"}) is not None
    n = conn.execute("SELECT COUNT(*) n FROM real_trade").fetchone()
    assert n["n"] == 3


def test_reject_invalid_targets(conn):
    ref = _fill(conn)
    assert real_account.correct_trade(conn, "NOPE", {"quantity": 1, "price": "1"}) is None
    assert real_account.correct_trade(
        conn, ref, {"quantity": 1, "price": "1", "symbol": "000001.SZ"}) is None
    assert real_account.correct_trade(
        conn, ref, {"quantity": 1, "price": "1", "side": "sell"}) is None
    assert real_account.correct_trade(conn, ref, {"quantity": 0, "price": "1"}) is None
    assert real_account.correct_trade(conn, ref, {"quantity": 1, "price": "-2"}) is None


def test_reject_unconfirmed(conn):
    ref = _fill(conn, confirm=False)
    assert real_account.correct_trade(conn, ref, {"quantity": 1, "price": "10.0"}) is None


def test_nav_curve_uses_corrected_qty(conn):
    for d, close in (("2026-12-09", "10.0"), ("2026-12-10", "12.0")):
        conn.execute(
            "INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high, low,"
            " close, volume) VALUES('600176.SH','akshare_daily',?||'T15:00:00+08:00',"
            " '10','11','9',?,100000)", (d, close))
    ref = _fill(conn, qty=10000, price="10.0", tdate="2026-12-09")
    real_account.correct_trade(conn, ref, {"quantity": 1000, "price": "10.0", "fee": "5"})
    curve = real_account.real_nav_curve(conn)
    # v204：nav 字段库内为 TEXT（与既有 NAV 管线一致），比较前显式 float()
    assert float(curve[-2]["nav"]) == pytest.approx(99995.0)
    assert float(curve[-1]["nav"]) == pytest.approx(101995.0)


def test_t1_sellable_recalc_via_flash_holdings(conn):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    yday = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    ref = _fill(conn, qty=10000, price="10.0", tdate=today)
    h = flash_alert._holdings(conn)
    assert h["600176.SH"]["real_sellable"] == 0
    real_account.correct_trade(
        conn, ref, {"quantity": 1000, "price": "10.0", "fee": "5",
                    "traded_date": yday})
    h2 = flash_alert._holdings(conn)
    assert h2["600176.SH"]["real_sellable"] == 1000


def test_first_buy_date_tracks_live_rows(conn):
    ref = _fill(conn, tdate="2026-12-09")
    assert real_account._first_buy_date(conn, "600176.SH") == "2026-12-09"
    real_account.correct_trade(
        conn, ref, {"quantity": 1000, "price": "10.0", "fee": "5",
                    "traded_date": "2026-12-01"})
    assert real_account._first_buy_date(conn, "600176.SH") == "2026-12-01"
