"""v240：今日期望 bar 数与缺口（可注入时钟——v210 纪律）。"""
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import db as madb
from market_assistant import live_workbench as lw


@pytest.fixture()
def conn(tmp_path):
    c = madb.open_db(tmp_path / "assistant.db")
    c.row_factory = sqlite3.Row
    yield c
    c.close()


def _bj(y, mo, d, h, mi):
    """构造北京时间对应的 UTC 时刻字符串（注入 data_health 的 now_iso）。"""
    return datetime(y, mo, d, h, mi, tzinfo=timezone(__import__("datetime").timedelta(hours=8))
                    ).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_expected_bars_sessions():
    E = lw._expected_bars_bj
    assert E(datetime(2026, 12, 14, 9, 0)) == 0       # 开盘前
    assert E(datetime(2026, 12, 14, 10, 0)) == 30     # 早盘一小时
    assert E(datetime(2026, 12, 14, 12, 0)) == 120    # 午休不增长
    assert E(datetime(2026, 12, 14, 14, 0)) == 180    # 午后累计
    assert E(datetime(2026, 12, 14, 15, 30)) == 240   # 收盘封顶
    assert E(datetime(2026, 12, 12, 10, 0)) == 0      # 周六休市


def test_gap_with_injected_clock(conn):
    today = (datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    conn.execute("INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high, low,"
                 " close, volume, amount) VALUES('600176.SH','akshare_forward',?,"
                 " '10','11','9','10.5',1000,0)", (f"{today}T02:00:00Z",))
    conn.commit()
    # 注入：北京 10:30（周一）→ 期望 60，实际 1 → 缺口 59
    h = lw.data_health(conn, now_iso=_bj(2026, 12, 14, 10, 30))
    bar = h["bars"][0]
    assert bar["expected"] == 60 and bar["today"] == 1 and bar["gap"] == 59
    # 注入休市日 → 期望 0，缺口 0（周末不嚷嚷）
    h2 = lw.data_health(conn, now_iso=_bj(2026, 12, 12, 10, 30))
    assert h2["bars"][0]["expected"] == 0 and h2["bars"][0]["gap"] == 0
