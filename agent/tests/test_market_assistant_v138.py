"""v138 回归：morning_spike_t 影子（急拉+量缩，只记不下单）。"""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_assistant import morning_spike

MB = """CREATE TABLE minute_bar(symbol TEXT NOT NULL, source TEXT NOT NULL,
 bar_end_ts TEXT NOT NULL, open TEXT, high TEXT, low TEXT, close TEXT, volume INTEGER NOT NULL,
 amount TEXT, price_caliber TEXT NOT NULL DEFAULT 'raw', is_final INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY(symbol,source,bar_end_ts));"""
FUNNEL = """CREATE TABLE strategy_funnel_daily(day TEXT, strategy_id TEXT, symbol TEXT,
 stage TEXT, reason TEXT, ref_id TEXT, count INTEGER, created_at TEXT,
 PRIMARY KEY(day, strategy_id, symbol, stage, reason, ref_id));"""


def _mk(tmp_path, vol_tail=300, spike=True, hour=9):
    c = sqlite3.connect(tmp_path / f"t_{hour}_{vol_tail}_{spike}.db")
    c.row_factory = sqlite3.Row
    c.executescript(MB)
    c.executescript(FUNNEL)
    for i in range(10):
        h = "10.26" if (spike and i == 4) else "10.2"
        cl = "10.25" if i >= 5 else "10.0"
        vol = 1000 if i < 7 else vol_tail
        c.execute("INSERT INTO minute_bar(symbol,source,bar_end_ts,open,high,low,close,"
                  "volume,is_final) VALUES('600176.SH','akshare_forward',?,'10',?,'9.9',"
                  "?, ?,1)", (f"2026-12-09T{hour:02d}:{31+i:02d}:00", h, cl, vol))
    c.commit()
    return c


def test_spike_fires_with_divergence(tmp_path):
    c = _mk(tmp_path)
    assert morning_spike.check(c, "600176.SH", "2026-12-09T01:40:00+00:00") == "fired"
    assert morning_spike.check(c, "600176.SH", "2026-12-09T01:41:00+00:00") == "shadow_fired"
    assert c.execute("SELECT count FROM strategy_funnel_daily WHERE stage='shadow_trigger'"
                     ).fetchone()["count"] == 1


def test_out_of_window_and_no_divergence(tmp_path):
    c1 = _mk(tmp_path, hour=11)
    assert morning_spike.check(c1, "600176.SH", "2026-12-09T03:40:00+00:00") == "quiet"
    c2 = _mk(tmp_path, vol_tail=1000)   # 量不缩
    assert morning_spike.check(c2, "600176.SH", "2026-12-09T01:40:00+00:00") == "quiet"


def test_naive_ts_treated_as_beijing(tmp_path):
    c = _mk(tmp_path)
    assert morning_spike.check(c, "600176.SH", "2026-12-09T09:40:00") in ("fired", "shadow_fired")
