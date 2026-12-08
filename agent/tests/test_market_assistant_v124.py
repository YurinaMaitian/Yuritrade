"""v124 回归：查账注入关联议题 + user_query 消费记录。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_assistant import db as madb, event_cards, issue_tracker, trader_ask
from market_assistant.scripts.universe_seed import CREATE_INSTRUMENT

DISCOVERY_DDL = """CREATE TABLE IF NOT EXISTS discovery_item(
 discovery_id TEXT PRIMARY KEY, adapter_id TEXT, adapter_version TEXT,
 route_id TEXT, source_item_id TEXT, canonical_url TEXT, title TEXT,
 raw_payload_hash TEXT, source_published_at TEXT, first_seen_at TEXT,
 retrieved_at TEXT, official_event_id TEXT, fact_status TEXT,
 coverage_flags TEXT);"""


class _Ok:
    ok = True
    structured = {"answer": "基于证据的回答"}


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
    return c, iid


def test_ask_injects_issue_and_records_ref(tmp_path):
    c, iid = _mk(tmp_path)
    az = _Az()   # 议题无证据链→无摘要→summary_version=None 也如实记录
    out = trader_ask.ask(c, az, "为什么今天候选有 600176？")
    assert "玻纤涨价潮" in az.prompts[0]
    refs = c.execute("SELECT * FROM issue_ref WHERE issue_id=?", (iid,)).fetchall()
    assert len(refs) == 1 and refs[0]["consumer"] == "user_query"
    assert "ask:" in refs[0]["consumer_ref"]


def test_no_issue_clean(tmp_path):
    c, _ = _mk(tmp_path)
    c.execute("UPDATE tracked_issue SET status='stale'")
    az = _Az()
    trader_ask.ask(c, az, "今天大盘怎么样")
    assert "议题《" not in az.prompts[0]
    assert c.execute("SELECT COUNT(*) FROM issue_ref").fetchone()[0] == 0
