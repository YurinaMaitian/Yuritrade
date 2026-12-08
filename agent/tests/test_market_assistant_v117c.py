"""v117c-1 回归：议题滚动摘要版本链 + 21:00 槽日刷幂等 + 全量重建。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_assistant import db as madb
from market_assistant import event_cards, issue_tracker

DISCOVERY_DDL = """CREATE TABLE IF NOT EXISTS discovery_item(
 discovery_id TEXT PRIMARY KEY, adapter_id TEXT, adapter_version TEXT,
 route_id TEXT, source_item_id TEXT, canonical_url TEXT, title TEXT,
 raw_payload_hash TEXT, source_published_at TEXT, first_seen_at TEXT,
 retrieved_at TEXT, official_event_id TEXT, fact_status TEXT,
 coverage_flags TEXT);"""


class _Ok:
    def __init__(self, summary, what_changed):
        self.ok = True
        self.structured = {"summary": summary, "what_changed": what_changed}


class _Az:
    def __init__(self):
        self.prompts = []

    def analyze(self, purpose, prompt, schema=None):
        self.prompts.append(prompt)
        return _Ok(f"摘要v{len(self.prompts)}", "合并了1条新证据")


class _BadAz(_Az):
    def analyze(self, purpose, prompt, schema=None):
        self.prompts.append(prompt)
        r = _Ok("", ""); r.ok = False; return r


def _add_card(c, cid, did, what, when):
    c.execute(
        "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
        " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
        " retrieved_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (did, "l2_flash", "0.1.3", "ths", "s_" + cid, "标题", "h", when, when))
    c.execute(
        "INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
        " importance, actionability, wake_status, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (cid, did, "AI 法案博弈", what, "w", "w", "high", "watch",
         "archived", when))


def _conn(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.executescript(DISCOVERY_DDL)
    event_cards.ensure_table(c)
    issue_tracker.ensure_tables(c)
    return c


def _mk(tmp_path):
    c = _conn(tmp_path)
    iid = issue_tracker.create_issue(c, "AI 法案博弈", actor="user")
    c.execute(
        "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
        " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
        " retrieved_at) VALUES(?,?,?,?,?,?,?,?,?)",
        ("d1", "l2_flash", "0.1.3", "ths", "s1", "标题", "h",
         "2026-12-08T06:00:00", "2026-12-08T06:00:00"))
    c.execute(
        "INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
        " importance, actionability, wake_status, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("c1", "d1", "AI 法案博弈", "午后拉升", "w", "w", "high", "watch",
         "archived", "2026-12-08T06:00:00"))
    issue_tracker.advance(c)
    return c, iid


def test_refresh_creates_version_and_second_evidence_v2(tmp_path):
    c, iid = _mk(tmp_path)
    az = _Az()
    out = issue_tracker.refresh_summaries(c, az)
    assert out["refreshed"] == 1
    v1 = c.execute("SELECT * FROM issue_summary WHERE issue_id=?", (iid,)).fetchall()
    assert len(v1) == 1 and v1[0]["version"] == 1
    # 无新证据 → 不刷新（幂等）
    assert issue_tracker.refresh_summaries(c, az)["refreshed"] == 0
    # 新证据 → v2，旧版仍在
    _add_card(c, "c2", "d2", "官方声明澄清", "2026-12-08T08:00:00")
    issue_tracker.advance(c)
    out2 = issue_tracker.refresh_summaries(c, az)
    assert out2["refreshed"] == 1
    vers = c.execute("SELECT version, content FROM issue_summary WHERE issue_id=?"
                     " ORDER BY version", (iid,)).fetchall()
    assert [v["version"] for v in vers] == [1, 2]
    assert vers[0]["content"] != vers[1]["content"]


def test_refresh_prompt_has_discipline_and_old_summary(tmp_path):
    c, iid = _mk(tmp_path)
    az = _Az()
    issue_tracker.refresh_summaries(c, az)
    p = az.prompts[0]
    assert "只许合并新证据" in p and "AI 法案博弈" in p
    # 第二次刷新 prompt 应含旧摘要
    _add_card(c, "c2", "d2", "官方回应落地", "2026-12-08T08:00:00")
    issue_tracker.advance(c)
    az2 = _Az()
    issue_tracker.refresh_summaries(c, az2)
    assert "摘要v1" in az2.prompts[0]


def test_failed_llm_keeps_watermark(tmp_path):
    c, iid = _mk(tmp_path)
    out = issue_tracker.refresh_summaries(c, _BadAz())
    assert out["failed"] == 1
    assert c.execute("SELECT COUNT(*) FROM issue_summary").fetchone()[0] == 0
    # 换好 analyzer 重试成功（水位未被污染）
    assert issue_tracker.refresh_summaries(c, _Az())["refreshed"] == 1


def test_rebuild_uses_all_evidence(tmp_path):
    c, iid = _mk(tmp_path)
    issue_tracker.refresh_summaries(c, _Az())
    _add_card(c, "c2", "d2", "监管问询", "2026-12-08T08:00:00")
    issue_tracker.advance(c)
    az = _Az()
    out = issue_tracker.rebuild_summary(c, az, iid)
    assert out["version"] == 2 and out["evidence_n"] == 2
    assert "（全量重建）" in c.execute(
        "SELECT what_changed FROM issue_summary WHERE issue_id=? AND version=2",
        (iid,)).fetchone()[0]
