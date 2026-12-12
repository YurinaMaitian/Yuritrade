"""v208/v210：universe_seed 双条件跳过根修 + --force。

v210：桩日期从写死绝对日期（2026-11-01..20）改为"今天减 N"全相对——旧写法
下桩窗口与"今天-40 天"种子的重叠随跑测日期漂移（用户机 12-11 撞 1 天去重
出 44，沙箱当天未撞出 45），按天抽风。全相对后四场景计数与墙钟日解耦。

场景期望（days=20，桩窗口 = 今天-1..今天-20）：
- 新鲜短历史（3 天：今天/今天-1/今天-2）→ 并集 21
- 新鲜达标（20 天：今天-1..今天-20）→ 跳过保持 20
- 陈旧（25 天：今天-40..今天-64，与桩窗口零重叠）→ 45
- force（窗口内 20 天再灌）→ 幂等不膨胀，仍 20
"""
import sqlite3
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import db as madb
from market_assistant.scripts import universe_seed


class _ILoc:
    def __init__(self, row):
        self.row = row

    def __getitem__(self, i):
        return self.row.t[i] if i < len(self.row.t) else None


class _Row:
    def __init__(self, t):
        self.t = t

    @property
    def iloc(self):
        return _ILoc(self)


def _mk_df():
    """v210：全相对桩——20 根日线，日期 = 今天-1 .. 今天-20。"""
    class _DF:
        columns = ["日期", "股票代码", "开盘", "最高", "最低", "收盘", "成交量", "成交额"]

        def __init__(self):
            self.rows = []
            for i in range(1, 21):
                d = (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
                self.rows.append((d, "", "10.0", "10.5", "9.5", "10.2", 1000, 0))

        def __len__(self):
            return len(self.rows)

        def iterrows(self):
            for idx, r in enumerate(self.rows):
                yield idx, _Row(r)

    return _DF()


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    c = madb.open_db(tmp_path / "assistant.db")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE IF NOT EXISTS instrument("
              " symbol TEXT PRIMARY KEY, code6 TEXT, name TEXT, exchange TEXT,"
              " is_etf INTEGER, is_st INTEGER, list_status TEXT, sector TEXT)")
    for sym, c6 in (("600176.SH", "600176"), ("000823.SZ", "000823"),
                    ("588200.SH", "588200"), ("600519.SH", "600519")):
        c.execute("INSERT OR REPLACE INTO instrument"
                  "(symbol, code6, name, exchange, is_etf, is_st, list_status)"
                  " VALUES(?,?,?,'SH',0,0,'L')", (sym, c6, sym))
    fake_ak = types.ModuleType("akshare")
    fake_ak.stock_zh_a_hist_sina = lambda **kw: _mk_df()
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    yield c
    c.close()


def _bars(conn, sym, n, newest_offset_days):
    """种 n 根日线，最新一根 = 今天 - newest_offset_days，往前逐日。"""
    for i in range(n):
        d = (datetime.now() - timedelta(days=newest_offset_days + i)).strftime("%Y-%m-%d")
        conn.execute("INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high,"
                     " low, close, volume, amount) VALUES(?, 'akshare_daily',"
                     " ? || 'T15:00:00+08:00', '10','11','9','10', 1000, 0)",
                     (sym, d))
    conn.commit()


def _n(conn, sym):
    return conn.execute("SELECT COUNT(*) n FROM minute_bar WHERE symbol=?",
                        (sym,)).fetchone()["n"]


def test_fresh_but_short_history_gets_completed(conn):
    """根修核心：新鲜但只有 3 天（< days=20）→ 必须补齐。
    种子 {今,今-1,今-2} ∪ 桩 {今-1..今-20} = 21 根。"""
    _bars(conn, "600176.SH", 3, 0)
    res = universe_seed.backfill(conn, days=20, fetcher=None, interval=0)
    assert res["todo"] >= 1
    assert _n(conn, "600176.SH") == 21


def test_fresh_and_enough_gets_skipped(conn):
    _bars(conn, "000823.SZ", 20, 1)
    universe_seed.backfill(conn, days=20, fetcher=None, interval=0)
    assert _n(conn, "000823.SZ") == 20


def test_stale_history_gets_refilled(conn):
    """陈旧 25 根（今-40..今-64）与桩窗口（今-1..今-20）零重叠 → 45。"""
    _bars(conn, "588200.SH", 25, 40)
    universe_seed.backfill(conn, days=20, fetcher=None, interval=0)
    assert _n(conn, "588200.SH") == 45


def test_force_refetch_is_idempotent(conn):
    """窗口内已有 20 根 → 跳过；force 重灌同窗口 → 幂等不膨胀，仍 20。"""
    _bars(conn, "600519.SH", 20, 1)
    universe_seed.backfill(conn, days=20, fetcher=None, interval=0)
    assert _n(conn, "600519.SH") == 20
    universe_seed.backfill(conn, days=20, fetcher=None, interval=0, force=True)
    assert _n(conn, "600519.SH") == 20
