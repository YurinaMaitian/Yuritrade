"""v121 回归：深研注入关联议题 + issue_ref 消费记录。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import db as madb
from market_assistant import event_cards, issue_tracker, nightly_screen

DISCOVERY_DDL = """CREATE TABLE IF NOT EXISTS discovery_item(
 discovery_id TEXT PRIMARY KEY, adapter_id TEXT, adapter_version TEXT,
 route_id TEXT, source_item_id TEXT, canonical_url TEXT, title TEXT,
 raw_payload_hash TEXT, source_published_at TEXT, first_seen_at TEXT,
 retrieved_at TEXT, official_event_id TEXT, fact_status TEXT,
 coverage_flags TEXT);"""

CREATE_INSTRUMENT = """CREATE TABLE IF NOT EXISTS instrument(
 symbol TEXT PRIMARY KEY, code6 TEXT, name TEXT, exchange TEXT,
 is_etf INTEGER, is_st INTEGER, list_status TEXT);"""


class _Ok:
    ok = True
    structured = {"support": ["s"], "against": ["a"], "unknowns": [],
                  "tomorrow_triggers": ["t"], "invalidations": ["i"]}


class _Az:
    def __init__(self):
        self.prompts = []

    def analyze(self, purpose, prompt, schema=None):
        self.prompts.append(prompt)
        return _Ok()


def _mk(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.executescript(CREATE_INSTRUMENT)
    c.executescript(DISCOVERY_DDL)
    event_cards.ensure_table(c)
    issue_tracker.ensure_tables(c)
    c.execute(
        "INSERT INTO instrument(symbol, code6, name, exchange, is_etf, is_st,"
        " list_status) VALUES(?,?,?,?,0,0,'L')",
        ("600176.SH", "600176", "中国巨石", "SH"))
    iid = issue_tracker.create_issue(c, "玻纤涨价潮", actor="user",
                                     symbol="600176.SH")
    c.execute(
        "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
        " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
        " retrieved_at) VALUES(?,?,?,?,?,?,?,?,?)",
        ("d1", "l2_flash", "0.1.3", "ths", "s1", "电子布涨价", "h",
         "2026-12-08T01:00:00", "2026-12-08T01:00:00"))
    c.execute(
        "INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
        " importance, actionability, wake_status, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("c1", "d1", "玻纤涨价潮", "午后拉升", "w", "w", "high", "watch",
         "archived", "2026-12-08T06:00:00"))
    issue_tracker.advance(c)
    c.execute(
        "INSERT INTO candidate_list(list_date, source, symbol, rank, note)"
        " VALUES(?,?,?,?,?)",
        ("2026-12-08", "nightly_screen", "600176.SH", 1,
         json.dumps({"name": "中国巨石", "deep": {}}, ensure_ascii=False)))
    c.commit()
    return c, iid


def test_deep_prompt_injects_issue_and_records_ref(tmp_path):
    c, iid = _mk(tmp_path)
    issue_tracker.refresh_summaries(c, _Az())   # 先长出摘要 v1
    az = _Az()
    out = nightly_screen.deep_research(c, az, "2026-12-08", 20)
    assert out["deep_done"] == 1
    p = az.prompts[0]
    assert "玻纤涨价潮" in p and "相关议题" in p
    refs = c.execute("SELECT * FROM issue_ref WHERE issue_id=?", (iid,)).fetchall()
    assert len(refs) == 1
    assert refs[0]["consumer"] == "candidate_deep"
    assert refs[0]["summary_version"] == 1
    assert "市场反应" in refs[0]["node_states"]
    assert "600176.SH:2026-12-08" in refs[0]["consumer_ref"]


def test_no_issue_no_section_no_ref(tmp_path):
    c, _ = _mk(tmp_path)
    c.execute("UPDATE tracked_issue SET status='stale'")   # 关掉议题
    az = _Az()
    nightly_screen.deep_research(c, az, "2026-12-08", 20)
    assert "相关议题" not in az.prompts[0]
    assert c.execute("SELECT COUNT(*) FROM issue_ref").fetchone()[0] == 0


def test_record_ref_idempotent(tmp_path):
    c, iid = _mk(tmp_path)
    issue_tracker.record_ref(c, iid, None, "candidate_deep", "600176.SH:2026-12-08", "x")
    issue_tracker.record_ref(c, iid, None, "candidate_deep", "600176.SH:2026-12-08", "x")
    assert c.execute("SELECT COUNT(*) FROM issue_ref").fetchone()[0] == 1
    lines = issue_tracker.issue_ref_lines(c, iid)
    assert lines and lines[0]["consumer"] == "candidate_deep"
