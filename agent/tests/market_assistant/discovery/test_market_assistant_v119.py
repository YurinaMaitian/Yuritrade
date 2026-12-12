"""v117c-3 回归：结案调度 + issue_calibration 回流。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import issue_tracker


def _mk(tmp_path, opened_ago_days=0):
    import sqlite3
    c = sqlite3.connect(tmp_path / "t.db")
    c.row_factory = sqlite3.Row
    issue_tracker.ensure_tables(c)
    from datetime import datetime, timedelta, timezone
    created = (datetime.now(timezone.utc)
               - timedelta(days=opened_ago_days)).isoformat()
    c.execute(
        "INSERT INTO tracked_issue(issue_id, title, symbol, status,"
        " source_card_id, week_bucket, created_at) VALUES(?,?,?,?,?,?,?)",
        ("manual_t1", "测试议题", None, "monitoring", None, "2026-W50", created))
    for name, desc in issue_tracker.NODE_TEMPLATES:
        c.execute(
            "INSERT INTO issue_node(node_id, issue_id, definition, required_tier)"
            " VALUES(?,?,?,?)",
            (f"manual_t1:{name}", "manual_t1", f"{name}：{desc}", "official"))
    c.commit()
    return c


def test_resolved_when_all_nodes_achieved(tmp_path):
    c = _mk(tmp_path)
    c.execute("UPDATE issue_node SET achieved_at='2026-12-08T10:00:00'")
    out = issue_tracker.close_check(c, quiet_days=5)
    assert out["resolved"] == 1 and out["stale"] == 0
    row = c.execute("SELECT * FROM issue_calibration").fetchone()
    assert row["outcome"] == "resolved" and row["calibration"] == "剧本命中"
    assert row["hit_rate"] == 1.0 and row["origin"] == "manual"
    assert c.execute("SELECT status FROM tracked_issue").fetchone()["status"] == "resolved"


def test_stale_after_quiet_days(tmp_path):
    c = _mk(tmp_path, opened_ago_days=6)
    out = issue_tracker.close_check(c, quiet_days=5)
    assert out["stale"] == 1 and out["resolved"] == 0
    row = c.execute("SELECT outcome, calibration, hit_rate"
                    " FROM issue_calibration").fetchone()
    assert row["outcome"] == "stale" and row["calibration"] == "不了了之"
    assert row["hit_rate"] == 0.0


def test_fresh_issue_untouched(tmp_path):
    c = _mk(tmp_path, opened_ago_days=0)
    assert issue_tracker.close_check(c, quiet_days=5) == {"resolved": 0, "stale": 0}
    assert c.execute("SELECT COUNT(*) FROM issue_calibration").fetchone()[0] == 0


def test_auto_origin_detected(tmp_path):
    c = _mk(tmp_path)
    c.execute("UPDATE tracked_issue SET issue_id='auto_abcd1234'")
    c.execute("UPDATE issue_node SET issue_id='auto_abcd1234'")
    c.execute("UPDATE issue_node SET achieved_at='x'")
    c.execute("UPDATE issue_node SET node_id='auto_abcd1234:' || substr(node_id, 12)")
    issue_tracker.close_check(c, quiet_days=5)
    assert c.execute("SELECT origin FROM issue_calibration").fetchone()["origin"] == "auto"


def test_close_check_idempotent(tmp_path):
    c = _mk(tmp_path)
    c.execute("UPDATE issue_node SET achieved_at='x'")
    issue_tracker.close_check(c, quiet_days=5)
    out2 = issue_tracker.close_check(c, quiet_days=5)
    assert out2 == {"resolved": 0, "stale": 0}   # 已结案的不再处理
