"""v129 回归：candidate_analyst 独立角色 + 20日技术摘要进深研 prompt。"""
import importlib
import json
import os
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

MB = """CREATE TABLE minute_bar(symbol TEXT NOT NULL, source TEXT NOT NULL,
 bar_end_ts TEXT NOT NULL, open TEXT, high TEXT, low TEXT, close TEXT, volume INTEGER NOT NULL,
 amount TEXT, price_caliber TEXT NOT NULL DEFAULT 'raw', is_final INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY(symbol,source,bar_end_ts))"""


def _bars(c):
    for i in range(10):
        d = f"2026-12-{i+1:02d}"
        p = 10.0 + i * 0.2
        for b in range(3):
            c.execute("INSERT INTO minute_bar(symbol,source,bar_end_ts,open,high,low,close,"
                      "volume,is_final) VALUES(?,?,?,?,?,?,?,?,1)",
                      ("600176.SH", "akshare_daily", f"{d}T09:3{b+1}:00", str(p),
                       str(p + 0.3), str(p - 0.3), str(p + 0.1),
                       1000 * (2 if (i == 9 and b == 2) else 1)))


def test_tech_summary_math():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(MB)
    _bars(c)
    s = nightly_screen._tech_summary(c, "600176.SH")
    assert "区间+17.8%" in s and "收盘11.90" in s and "MA20偏离+8.2%" in s
    assert "量比1.29" in s and "5日高12.10" in s
    assert nightly_screen._tech_summary(c, "000001.SZ") == "" or "数据不足" in \
        nightly_screen._tech_summary(c, "000001.SZ")


def test_prompt_contains_tech_summary():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE candidate_list(id INTEGER PRIMARY KEY AUTOINCREMENT,
        list_date TEXT, source TEXT, symbol TEXT, rank INTEGER, note TEXT)""")
    c.executescript(MB)
    _bars(c)
    c.execute("""CREATE TABLE discovery_item(discovery_id TEXT PRIMARY KEY,
        adapter_id TEXT, adapter_version TEXT, route_id TEXT, source_item_id TEXT,
        canonical_url TEXT, title TEXT, raw_payload_hash TEXT, source_published_at TEXT,
        first_seen_at TEXT, retrieved_at TEXT, official_event_id TEXT, fact_status TEXT,
        coverage_flags TEXT)""")
    c.execute("""CREATE TABLE event_card(card_id TEXT PRIMARY KEY, discovery_id TEXT,
        theme TEXT, what TEXT, why TEXT, watch TEXT, importance TEXT, actionability TEXT,
        wake_status TEXT, model_env TEXT, cost_cny REAL, created_at TEXT)""")
    c.execute("INSERT INTO candidate_list(list_date,source,symbol,rank,note)"
              " VALUES(?,?,?,?,?)",
              ("2026-12-08", "nightly_screen", "600176.SH", 1,
               json.dumps({"name": "中国巨石", "deep": {}}, ensure_ascii=False)))
    c.commit()
    seen = []

    class _O:
        ok = True

    class _Az:
        def analyze(self, purpose, prompt, schema=None):
            seen.append(prompt)
            o = _O()
            o.structured = {"support": ["s"], "against": ["a"], "unknowns": [],
                            "tomorrow_triggers": ["t"], "invalidations": ["i"]}
            return o

    out = nightly_screen.deep_research(c, _Az(), "2026-12-08", 20)
    assert out["deep_done"] == 1
    assert "近20日技术摘要（确定性计算" in seen[0]
    assert "量比1.29" in seen[0]


def test_candidate_analyst_env_fallback(monkeypatch):
    import market_assistant.llm.client as cl_mod

    class _FakeMsg:
        content = '{"x": 1}'

    class _FakeChat:
        def __init__(self, **kw):
            self.m = kw.get("model")

        def invoke(self, p):
            return _FakeMsg()

    fake_lc = types.ModuleType("langchain_openai")
    fake_lc.ChatOpenAI = _FakeChat
    monkeypatch.setitem(sys.modules, "langchain_openai", fake_lc)
    importlib.reload(cl_mod)
    monkeypatch.delenv("CANDIDATE_ANALYST_MODEL", raising=False)
    monkeypatch.setenv("CHEAP_WORKER_MODEL", "fake-x")
    cf = cl_mod.openai_compatible_client()
    out, _ = cf("CANDIDATE_ANALYST_MODEL", "p", 100)
    assert out == {"x": 1}
