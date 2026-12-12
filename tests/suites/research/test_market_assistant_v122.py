"""v122 回归：盘前整合 digest + 深研消费 + 槽位开关。"""
import json
import sys
from pathlib import Path

import pytest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

TODAY = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
_TS1 = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
_TS2 = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()

from market_assistant import db as madb, event_cards, issue_tracker, nightly_screen, premarket
from market_assistant.scripts.universe_seed import CREATE_INSTRUMENT

DISCOVERY_DDL = """CREATE TABLE IF NOT EXISTS discovery_item(
 discovery_id TEXT PRIMARY KEY, adapter_id TEXT, adapter_version TEXT,
 route_id TEXT, source_item_id TEXT, canonical_url TEXT, title TEXT,
 raw_payload_hash TEXT, source_published_at TEXT, first_seen_at TEXT,
 retrieved_at TEXT, official_event_id TEXT, fact_status TEXT,
 coverage_flags TEXT);"""


class _Ok:
    def __init__(self, themes):
        self.ok = True
        self.structured = {"themes": themes}


class _Az:
    def __init__(self, themes):
        self.prompts = []
        self._themes = themes

    def analyze(self, purpose, prompt, schema=None):
        self.prompts.append(prompt)
        return _Ok(self._themes)


def _mk(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.executescript(CREATE_INSTRUMENT)
    c.executescript(DISCOVERY_DDL)
    event_cards.ensure_table(c)
    premarket.ensure_tables(c)
    issue_tracker.ensure_tables(c)
    c.execute(
        "INSERT INTO instrument(symbol, code6, name, exchange, is_etf, is_st,"
        " list_status) VALUES(?,?,?,?,0,0,'L')",
        ("600176.SH", "600176", "中国巨石", "SH"))
    c.execute(
        "INSERT INTO candidate_list(list_date, source, symbol, rank, note)"
        " VALUES(?,?,?,?,?)",
        (TODAY, "nightly_screen", "600176.SH", 1,
         json.dumps({"name": "中国巨石", "deep": {}}, ensure_ascii=False)))
    def card(cid, theme, title):
        c.execute(
            "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
            " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
            " retrieved_at) VALUES(?,?,?,?,?,?,?,?,?)",
            ("d_" + cid, "l2_flash", "0.1.3", "ths", "s" + cid, title, "h",
             _TS1, _TS1))
        c.execute(
            "INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
            " importance, actionability, wake_status, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (cid, "d_" + cid, theme, "w", "w", "w", "high", "watch",
             "archived", _TS2))
    card("c1", "玻纤涨价", "中国巨石：电子布提价 10%")
    card("c2", "玻纤涨价", "玻纤库存降至低位")
    c.commit()
    return c


THEMES = [{"theme": "玻纤涨价潮", "affected_symbols": ["600176.SH"],
           "summary": "玻纤库存低位+电子布提价10%", "watch": ["龙头扩产公告"]}]


def test_build_digest_once_and_idempotent(tmp_path):
    c = _mk(tmp_path)
    az = _Az(THEMES)
    out = premarket.build_digest(c, az)
    assert out.get("themes") == 1 and len(az.prompts) == 1
    row = c.execute("SELECT themes_json, cutoff_at FROM premarket_digest").fetchone()
    assert json.loads(row[0])[0]["affected_symbols"] == ["600176.SH"]
    assert "+08:00" in row[1]
    assert premarket.build_digest(c, az)["skipped"] == "exists"   # 幂等
    assert len(az.prompts) == 1


def test_digest_for_symbol(tmp_path):
    c = _mk(tmp_path)
    premarket.build_digest(c, _Az(THEMES))
    hits = premarket.digest_for(c, "600176.SH")
    assert len(hits) == 1 and hits[0]["theme"] == "玻纤涨价潮"
    assert premarket.digest_for(c, "000001.SZ") == []


def test_deep_research_consumes_digest(tmp_path):
    c = _mk(tmp_path)
    premarket.build_digest(c, _Az(THEMES), day=TODAY)
    az = _Az([])
    out = nightly_screen.deep_research(c, az, TODAY, 20)
    assert out["deep_done"] == 1
    assert "盘前主题整合" in az.prompts[0]
    assert "玻纤涨价潮" in az.prompts[0]
