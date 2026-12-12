"""v128 回归：deep 列表项对象→字符串规范化（防 React #31）。"""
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


def _conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE candidate_list(id INTEGER PRIMARY KEY AUTOINCREMENT,
        list_date TEXT, source TEXT, symbol TEXT, rank INTEGER, note TEXT)""")
    c.execute("""CREATE TABLE discovery_item(discovery_id TEXT PRIMARY KEY,
        adapter_id TEXT, adapter_version TEXT, route_id TEXT, source_item_id TEXT,
        canonical_url TEXT, title TEXT, raw_payload_hash TEXT, source_published_at TEXT,
        first_seen_at TEXT, retrieved_at TEXT, official_event_id TEXT,
        fact_status TEXT, coverage_flags TEXT)""")
    c.execute("""CREATE TABLE event_card(card_id TEXT PRIMARY KEY,
        discovery_id TEXT, theme TEXT, what TEXT, why TEXT, watch TEXT,
        importance TEXT, actionability TEXT, wake_status TEXT, model_env TEXT,
        cost_cny REAL, created_at TEXT)""")
    return c


class _O:
    ok = True


class _Az:
    def analyze(self, purpose, prompt, schema=None):
        o = _O()
        o.structured = {"support": ["s1"],
                        "against": [{"condition": "a1", "meaning": "风险"}],
                        "unknowns": [],
                        "tomorrow_triggers": [{"condition": "28.49元上方",
                                               "meaning": "放量突破"}],
                        "invalidations": ["失效"]}
        return o


def test_norm_item_variants():
    assert nightly_screen._norm_item("纯文本") == "纯文本"
    assert nightly_screen._norm_item({"condition": "c", "meaning": "m"}) == "c"
    assert nightly_screen._norm_item({"other": "k"}) == '{"other": "k"}'
    assert nightly_screen._norm_item(123) == "123"


def test_intake_normalizes_objects():
    c = _conn()
    c.execute("INSERT INTO candidate_list(list_date,source,symbol,rank,note)"
              " VALUES(?,?,?,?,?)",
              ("2026-12-08", "nightly_screen", "600176.SH", 1,
               json.dumps({"name": "中国巨石", "deep": {}}, ensure_ascii=False)))
    c.commit()
    out = nightly_screen.deep_research(c, _Az(), "2026-12-08", 20)
    assert out["deep_done"] == 1
    note = json.loads(c.execute("SELECT note FROM candidate_list").fetchone()[0])
    assert isinstance(note["deep"]["against"][0], str)
    assert isinstance(note["deep"]["tomorrow_triggers"][0], str)
    assert "28.49" in note["deep"]["tomorrow_triggers"][0]
