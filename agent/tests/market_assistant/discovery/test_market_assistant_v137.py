"""v137 回归：affected_symbols 带方向（情报提名承压剔除）。"""
import json
import sqlite3
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

_fwd = types.ModuleType("market_assistant.forward")
_fwd._strategy_inputs = lambda conn, day, syms: ({}, {})
sys.modules.setdefault("market_assistant.forward", _fwd)

from market_assistant import nightly_screen
from market_assistant.scripts.universe_seed import CREATE_INSTRUMENT

DISC = """CREATE TABLE discovery_item(discovery_id TEXT PRIMARY KEY, adapter_id TEXT,
 adapter_version TEXT, route_id TEXT, source_item_id TEXT, canonical_url TEXT, title TEXT,
 raw_payload_hash TEXT, source_published_at TEXT, first_seen_at TEXT, retrieved_at TEXT,
 official_event_id TEXT, fact_status TEXT, coverage_flags TEXT);"""


@pytest.fixture
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "t.db")
    c.row_factory = sqlite3.Row
    c.executescript(CREATE_INSTRUMENT)
    c.executescript(DISC)
    c.execute("""CREATE TABLE event_card(card_id TEXT PRIMARY KEY, discovery_id TEXT,
        symbol TEXT, theme TEXT, what TEXT, why TEXT, watch TEXT, entities_json TEXT,
        affected_symbols_json TEXT, relations_json TEXT, importance TEXT, actionability TEXT,
        wake_status TEXT, model_env TEXT, cost_cny REAL, created_at TEXT)""")
    for sym, c6, nm in [("600176.SH", "600176", "中国巨石"),
                        ("000823.SZ", "000823", "超声电子"),
                        ("300502.SZ", "300502", "新易盛")]:
        c.execute("INSERT INTO instrument(symbol,code6,name,exchange,is_etf,is_st,list_status)"
                  " VALUES(?,?,?,?,0,0,'L')", (sym, c6, nm, "SH" if c6[0] == "6" else "SZ"))
    c.execute("INSERT INTO discovery_item(discovery_id,adapter_id,adapter_version,route_id,"
              "source_item_id,title,raw_payload_hash,first_seen_at,retrieved_at)"
              " VALUES('d1','l2_flash','0.1.3','ths','s1','某卡','h',"
              "'2026-12-08T01:00:00','2026-12-08T01:00:00')")
    c.execute("INSERT INTO event_card(card_id,discovery_id,theme,what,why,watch,importance,"
              "actionability,wake_status,created_at,affected_symbols_json)"
              " VALUES('c1','d1','t','覆铜板涨价','受益','w','high','watch','archived',"
              "'2026-12-08T02:00:00',?)",
              (json.dumps([{"symbol": "600176.SH", "direction": "受益"},
                           {"symbol": "300502.SZ", "direction": "承压"},
                           {"symbol": "000823.SZ"}], ensure_ascii=False),))
    c.commit()
    return c


def test_intel_picks_direction_weighting(conn):
    picks = nightly_screen._intel_picks(conn, "2026-12-08")
    syms = {s for s, _ in picks}
    assert "600176.SH" in syms      # 受益：提名
    assert "000823.SZ" in syms      # 旧裸字符串：按中性计，提名
    assert "300502.SZ" not in syms  # 承压：剔除
