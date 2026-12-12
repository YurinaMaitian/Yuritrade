"""v117c-2 回归：tracked_issues 四层卡数据（摘要/节点/证据/校准）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import db as madb
from market_assistant import event_cards, issue_tracker, live_workbench as lw

DISCOVERY_DDL = """CREATE TABLE IF NOT EXISTS discovery_item(
 discovery_id TEXT PRIMARY KEY, adapter_id TEXT, adapter_version TEXT,
 route_id TEXT, source_item_id TEXT, canonical_url TEXT, title TEXT,
 raw_payload_hash TEXT, source_published_at TEXT, first_seen_at TEXT,
 retrieved_at TEXT, official_event_id TEXT, fact_status TEXT,
 coverage_flags TEXT);"""


class _Ok:
    ok = True
    structured = {"summary": "议题在发酵", "what_changed": "合并1条"}


class _Az:
    def analyze(self, purpose, prompt, schema=None):
        return _Ok()


def _mk(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.executescript(DISCOVERY_DDL)
    event_cards.ensure_table(c)
    issue_tracker.ensure_tables(c)
    iid = issue_tracker.create_issue(c, "AI 法案博弈", actor="user")
    c.execute(
        "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
        " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
        " retrieved_at) VALUES(?,?,?,?,?,?,?,?,?)",
        ("d1", "l2_flash", "0.1.3", "ths", "s1", "CEO 承认推动法案", "h",
         "2026-12-08T01:00:00", "2026-12-08T01:00:00"))
    c.execute(
        "INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
        " importance, actionability, wake_status, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("c1", "d1", "AI 法案博弈", "午后拉升", "w", "w", "high", "watch",
         "archived", "2026-12-08T06:00:00"))
    issue_tracker.advance(c)
    issue_tracker.refresh_summaries(c, _Az())
    return c, iid


def test_four_layer_payload(tmp_path):
    c, iid = _mk(tmp_path)
    rows = lw.tracked_issues(c)
    assert len(rows) == 1
    it = rows[0]
    assert it["summary"]["content"] == "议题在发酵"
    assert it["summary"]["version"] == 1 and it["summary_versions"] == 1
    assert len(it["nodes"]) == 4 and any(n["done"] for n in it["nodes"])
    assert len(it["evidence"]) == 1 and it["evidence"][0]["title"] == "CEO 承认推动法案"
    assert it["calibration"] is None
    # 结案后校准出现
    issue_tracker.close_check(c, quiet_days=0) if False else None
    c.execute("UPDATE issue_node SET achieved_at='2026-12-08T10:00:00'")
    issue_tracker.close_check(c)
    rows2 = lw.tracked_issues(c)
    assert rows2[0]["calibration"]["outcome"] == "resolved"
