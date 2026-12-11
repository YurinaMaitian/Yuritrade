"""v205：名称→代码核验守卫（三次张冠李戴实案根修：禁瞎猜后缀/禁 LIMIT 1 静默挑）。"""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_assistant import db as madb
from market_assistant import live_workbench as lw
from market_assistant import symbol_guard


@pytest.fixture()
def conn(tmp_path):
    c = madb.open_db(tmp_path / "assistant.db")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE IF NOT EXISTS instrument("
              " symbol TEXT PRIMARY KEY, code6 TEXT, name TEXT, exchange TEXT,"
              " is_etf INTEGER, is_st INTEGER, list_status TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS user_watch("
              " symbol TEXT PRIMARY KEY, note TEXT, created_at TEXT)")
    c.commit()
    yield c
    c.close()


def _seed(conn):
    rows = [
        ("600176.SH", "600176", "中国巨石", "SH", 0),
        ("588200.SH", "588200", "科创芯片ETF", "SH", 1),
        ("588170.SH", "588170", "科创产业ETF", "SH", 1),
        ("000001.SZ", "000001", "平安银行", "SZ", 0),
        ("000001.SH", "000001", "测试同名A", "SH", 0),
    ]
    for r in rows:
        conn.execute("INSERT OR REPLACE INTO instrument"
                     "(symbol, code6, name, exchange, is_etf, is_st, list_status)"
                     " VALUES(?,?,?,?,?,0,'L')", r)
    conn.commit()


# ---------- resolve_symbol_strict ----------

def test_full_symbol_exact_match(conn):
    _seed(conn)
    sym, err, _ = symbol_guard.resolve_symbol_strict(conn, "600176.SH")
    assert sym == "600176.SH" and err == ""


def test_full_symbol_wrong_suffix_rejected(conn):
    _seed(conn)
    sym, err, cands = symbol_guard.resolve_symbol_strict(conn, "600176.SZ")
    assert sym == "" and err == "code_not_in_universe"
    assert len(cands) == 1  # 库里有 600176 但后缀不符 → 拒绝不放行


def test_six_digit_unique_ok(conn):
    _seed(conn)
    sym, err, _ = symbol_guard.resolve_symbol_strict(conn, "588200")
    assert sym == "588200.SH" and err == ""


def test_six_digit_not_in_lib_rejected_no_guess(conn):
    """根修：旧版对库外 6 位数字瞎猜 .SH/.SZ（588200/588170/159583 实案）。"""
    _seed(conn)
    sym, err, cands = symbol_guard.resolve_symbol_strict(conn, "999999")
    assert sym == "" and err == "code_not_in_universe"
    assert not any(str(c[0]).endswith((".SH", ".SZ")) for c in cands)


def test_ambiguous_code_rejected(conn):
    _seed(conn)
    sym, err, cands = symbol_guard.resolve_symbol_strict(conn, "000001")
    assert sym == "" and err == "ambiguous_code" and len(cands) == 2


def test_exact_name_ok(conn):
    _seed(conn)
    sym, err, _ = symbol_guard.resolve_symbol_strict(conn, "中国巨石")
    assert sym == "600176.SH" and err == ""


def test_fuzzy_unique_ok(conn):
    _seed(conn)
    sym, err, _ = symbol_guard.resolve_symbol_strict(conn, "中国巨")
    assert sym == "600176.SH" and err == ""


def test_fuzzy_multi_rejected_no_silent_pick(conn):
    """根修：旧版 LIKE LIMIT 1 静默挑第一条。"""
    _seed(conn)
    sym, err, cands = symbol_guard.resolve_symbol_strict(conn, "科创")
    assert sym == "" and err == "ambiguous_name"
    assert len(cands) == 2


def test_name_not_found(conn):
    _seed(conn)
    sym, err, _ = symbol_guard.resolve_symbol_strict(conn, "不存在股份公司")
    assert sym == "" and err == "name_not_found"


# ---------- add_watch 守卫 ----------

def test_add_watch_resolves_name_to_canonical(conn):
    _seed(conn)
    lw.add_watch(conn, "中国巨石", "测试")
    row = conn.execute("SELECT symbol, note FROM user_watch").fetchone()
    assert row["symbol"] == "600176.SH" and row["note"] == "测试"


def test_add_watch_rejects_unknown_with_audit(conn):
    _seed(conn)
    with pytest.raises(ValueError):
        lw.add_watch(conn, "999999")
    n = conn.execute("SELECT COUNT(*) n FROM user_watch").fetchone()
    assert n["n"] == 0
    a = conn.execute("SELECT COUNT(*) n FROM audit_log"
                     " WHERE action='watch_rejected'").fetchone()
    assert a["n"] == 1


def test_add_watch_rejects_ambiguous_name(conn):
    _seed(conn)
    with pytest.raises(ValueError):
        lw.add_watch(conn, "科创")


# ---------- 库容体检 ----------

def test_integrity_audit_catches_bad_rows(conn):
    _seed(conn)
    conn.execute("INSERT OR REPLACE INTO instrument"
                 "(symbol, code6, name, exchange, is_etf, is_st, list_status)"
                 " VALUES('159583.SZ','159582','','SZ',0,0,'L')")  # 空名+前缀不符
    conn.execute("INSERT OR REPLACE INTO instrument"
                 "(symbol, code6, name, exchange, is_etf, is_st, list_status)"
                 " VALUES('515880.SH','515880','通信ETF','SH',0,0,'L')")  # ETF 未打标
    probs = symbol_guard.audit_instrument_integrity(conn)
    kinds = {p["kind"] for p in probs}
    assert "empty_name" in kinds
    assert "code6_mismatch" in kinds
    assert "etf_flag_mismatch" in kinds
    assert "dup_code6" in kinds  # 000001 双所
