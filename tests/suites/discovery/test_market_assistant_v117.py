"""v117a 回归：议题立项三通道之机器门槛修正 + 人工立项。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import issue_tracker


def _conn(tmp_path):
    from market_assistant import db as madb
    from market_assistant import event_cards
    c = madb.open_db(tmp_path / "t.db")
    event_cards.ensure_table(c)
    issue_tracker.ensure_tables(c)
    return c


def _card(c, cid, theme, importance="high", actionability="watch"):
    c.execute(
        "INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
        " importance, actionability, wake_status, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (cid, "d_" + cid, theme, "w", "w", "w", importance, actionability,
         "archived", "2026-12-08T06:00:00"))


DAY = "2026-12-08"


def test_single_high_watch_card_not_triggered(tmp_path):
    c = _conn(tmp_path)
    _card(c, "c1", "AI 法案博弈")
    assert issue_tracker.auto_create(c, DAY)["created"] == 0


def test_position_risk_triggers(tmp_path):
    c = _conn(tmp_path)
    _card(c, "c1", "AI 法案博弈", actionability="position_risk")
    out = issue_tracker.auto_create(c, DAY)
    assert out["created"] == 1
    row = c.execute("SELECT issue_id, source_card_id FROM tracked_issue").fetchone()
    assert row["issue_id"].startswith("auto_") and row["source_card_id"] == "c1"
    audit = c.execute("SELECT detail_json FROM audit_log"
                      " WHERE action='tracked_issue_created'").fetchone()
    assert json.loads(audit["detail_json"])["trigger"] == "position_risk"
    assert c.execute("SELECT COUNT(*) n FROM issue_node").fetchone()["n"] == 4


def test_theme_repeat_triggers_once(tmp_path):
    c = _conn(tmp_path)
    _card(c, "c1", "量子计算产业化")
    _card(c, "c2", "量子计算产业化")
    out = issue_tracker.auto_create(c, DAY)
    assert out["created"] == 1          # 同 theme 两张卡只立一个议题
    assert issue_tracker.auto_create(c, DAY)["created"] == 0   # 幂等


def test_critical_still_triggers(tmp_path):
    c = _conn(tmp_path)
    _card(c, "c1", "地缘冲突升级", importance="critical")
    assert issue_tracker.auto_create(c, DAY)["created"] == 1


def test_manual_create_issue(tmp_path):
    c = _conn(tmp_path)
    iid = issue_tracker.create_issue(c, "Anthropic AI 法案博弈",
                                     actor="user", seed_card_id="c9")
    assert iid.startswith("manual_")
    row = c.execute("SELECT title, status, source_card_id FROM tracked_issue"
                    " WHERE issue_id=?", (iid,)).fetchone()
    assert row["title"] == "Anthropic AI 法案博弈" and row["source_card_id"] == "c9"
    assert c.execute("SELECT COUNT(*) n FROM issue_node WHERE issue_id=?",
                     (iid,)).fetchone()["n"] == 4
    audit = json.loads(c.execute(
        "SELECT detail_json FROM audit_log WHERE action='tracked_issue_created'"
        " AND detail_json LIKE '%manual%'").fetchone()["detail_json"])
    assert audit["origin"] == "manual"


def test_manual_create_requires_title(tmp_path):
    c = _conn(tmp_path)
    with pytest.raises(ValueError):
        issue_tracker.create_issue(c, "   ")
