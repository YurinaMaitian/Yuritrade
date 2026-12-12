"""v238：数据健康（spec §17A.6 DQI MVP）——分块容错与口径。"""
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import db as madb
from market_assistant import live_workbench as lw


@pytest.fixture()
def conn(tmp_path):
    c = madb.open_db(tmp_path / "assistant.db")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE IF NOT EXISTS instrument("
              " symbol TEXT PRIMARY KEY, code6 TEXT, name TEXT, exchange TEXT,"
              " is_etf INTEGER, is_st INTEGER, list_status TEXT, sector TEXT)")
    c.commit()
    yield c
    c.close()


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def test_health_blocks_happy(conn):
    today = _today()
    ts = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high, low,"
                 " close, volume, amount) VALUES('600176.SH','akshare_forward',?,"
                 " '10','11','9','10.5',1000,0)", (ts,))   # v238.1：插入算好的 ts，勿用字面量
    conn.execute("INSERT INTO audit_log(at, actor, action, detail_json)"
                 " VALUES(?, 't', 'candidate_deep_research', '{}')", (f"{today}T01:00:00Z",))
    conn.execute("INSERT INTO instrument VALUES('600176.SH','600176','中国巨石','SH',0,0,'L','建材')")
    conn.commit()
    h = lw.data_health(conn)
    assert h["bars"] and h["bars"][0]["symbol"] == "600176.SH"
    assert h["bars"][0]["age_min"] is not None and h["bars"][0]["age_min"] < 30
    assert h["bars"][0]["today"] == 1
    slot = next(s for s in h["slots"] if s["action"] == "candidate_deep_research")
    assert slot["today"] == 1
    assert h["universe"]["instruments"] == 1 and h["universe"]["with_sector"] == 1


def test_health_missing_tables_partial(conn):
    conn.execute("DROP TABLE instrument")
    h = lw.data_health(conn)
    assert h["bars"] == [] and h["slots"] and h["universe"] == {}
