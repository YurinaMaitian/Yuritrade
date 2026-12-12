"""v123 回归：候选热加载（盘前并入观察池，in-place 生效）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant.candidate_reload import candidate_hot_reload as cr

DAY = "2026-12-09"


def _conn(tmp_path):
    import sqlite3
    c = sqlite3.connect(tmp_path / "t.db")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS candidate_list(
        id INTEGER PRIMARY KEY AUTOINCREMENT, list_date TEXT, source TEXT,
        symbol TEXT, rank INTEGER, note TEXT)""")
    for sym in ("600176.SH", "000001.SZ", "600176.SH"):
        c.execute("INSERT INTO candidate_list(list_date, source, symbol, rank, note)"
                  " VALUES(?,?,?,?,?)", (DAY, "nightly_screen", sym, 1, "{}"))
    c.commit()
    return c


NOW_0905 = "2026-12-09T01:05:00"   # UTC = 09:05 +08


def test_reload_merges_and_dedup(tmp_path):
    c = _conn(tmp_path)
    symbols = ["600000"]
    state = {"day": ""}
    added = cr(c, symbols, state, NOW_0905)
    assert added == 2 and sorted(symbols) == ["000001", "600000", "600176"]
    assert state["day"] == DAY
    assert cr(c, symbols, state, NOW_0905) == 0  # 幂等


def test_before_0900_blocked(tmp_path):
    c = _conn(tmp_path)
    symbols = []
    state = {"day": ""}
    assert cr(c, symbols, state, "2026-12-09T00:59:00") == 0
    assert symbols == [] and not state.get("day")


def test_restart_same_day_merges_once(tmp_path):
    c = _conn(tmp_path)
    symbols = ["600176"]
    state = {"day": ""}
    assert cr(c, symbols, state, NOW_0905) == 1  # 只补新的
    assert symbols == ["600176", "000001"]
