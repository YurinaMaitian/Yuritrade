"""v117b 回归：节点 keyword_sets + advance 证据链 + 水位续扫。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import db as madb
from market_assistant import event_cards, issue_tracker

DISCOVERY_DDL = """CREATE TABLE IF NOT EXISTS discovery_item(
 discovery_id TEXT PRIMARY KEY, adapter_id TEXT, adapter_version TEXT,
 route_id TEXT, source_item_id TEXT, canonical_url TEXT, title TEXT,
 raw_payload_hash TEXT, source_published_at TEXT, first_seen_at TEXT,
 retrieved_at TEXT, official_event_id TEXT, fact_status TEXT,
 coverage_flags TEXT);"""


def _conn(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.executescript(DISCOVERY_DDL)
    event_cards.ensure_table(c)
    issue_tracker.ensure_tables(c)
    return c


def _card(c, cid, theme, what, title="标题", when="2026-12-08T06:00:00"):
    c.execute(
        "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
        " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
        " retrieved_at) VALUES(?,?,?,?,?,?,?,?,?)",
        ("d_" + cid, "l2_flash", "0.1.3", "ths", "s_" + cid, title, "h",
         when, when))
    c.execute(
        "INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
        " importance, actionability, wake_status, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (cid, "d_" + cid, theme, what, "w", "w", "high", "watch", "archived", when))


DAY = "2026-12-08"


def test_advance_links_evidence_and_hits_node(tmp_path):
    c = _conn(tmp_path)
    issue_tracker.create_issue(c, "AI 法案博弈", actor="user")
    _card(c, "c1", "AI 法案博弈", "午后直线拉升封板，板块情绪极致")
    out = issue_tracker.advance(c)
    assert out["scanned"] == 1 and out["linked"] == 1 and out["nodes_hit"] >= 1
    ev = c.execute("SELECT * FROM issue_evidence").fetchone()
    assert ev is not None and ev["card_id"] == "c1"
    node = c.execute(
        "SELECT achieved_at, evidence_json FROM issue_node"
        " WHERE issue_id LIKE 'manual_%' AND definition LIKE '市场反应%'").fetchone()
    assert node["achieved_at"] and json.loads(node["evidence_json"])["card_id"] == "c1"


def test_advance_watermark_no_rescan(tmp_path):
    c = _conn(tmp_path)
    issue_tracker.create_issue(c, "AI 法案博弈", actor="user")
    _card(c, "c1", "AI 法案博弈", "拉升")
    issue_tracker.advance(c)
    out2 = issue_tracker.advance(c)   # 水位已越过 c1
    assert out2["scanned"] == 0


def test_advance_unmatched_card_no_evidence(tmp_path):
    c = _conn(tmp_path)
    issue_tracker.create_issue(c, "AI 法案博弈", actor="user")
    _card(c, "c9", "完全无关的主题", "某地暴雨")
    out = issue_tracker.advance(c)
    assert out["scanned"] == 1 and out["linked"] == 0
    assert c.execute("SELECT COUNT(*) FROM issue_evidence").fetchone()[0] == 0


def test_node_not_rehit_after_achieved(tmp_path):
    c = _conn(tmp_path)
    issue_tracker.create_issue(c, "AI 法案博弈", actor="user")
    _card(c, "c1", "AI 法案博弈", "午后放量拉升")
    issue_tracker.advance(c)
    _card(c, "c2", "AI 法案博弈", "尾盘再次拉升", when="2026-12-08T07:00:00")
    out = issue_tracker.advance(c)
    assert out["scanned"] == 1 and out["linked"] == 1 and out["nodes_hit"] == 0
    assert c.execute("SELECT COUNT(*) FROM issue_evidence").fetchone()[0] == 2
