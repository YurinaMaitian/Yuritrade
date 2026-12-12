"""Gate 0（v70）：漏斗诊断 + NO_CHANGE 调度心跳标记。"""
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant import funnel_diagnose as FD
from src.market_assistant.live_workbench import trader_activity


@pytest.fixture
def conn(tmp_path):
    c = ma_db.open_db(tmp_path / "fd.db")
    c.execute(
        "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version, route_id,"
        " source_item_id, title, raw_payload_hash, first_seen_at, retrieved_at)"
        " VALUES('d1','l2_flash','0.1.3','em','s1','测试','h','t','2026-12-07T06:00:00+00:00')")
    c.execute(
        "INSERT INTO strategy_funnel_daily(day, symbol, strategy_id, stage, count, created_at)"
        " VALUES('2026-12-07','600176.SH','opening_behavior_v1','feature_ready',2,"
        " '2026-12-07T06:00:00+00:00')")
    c.execute(
        "INSERT INTO market_wake_event VALUES('w1','live','ALL','watcher','k',"
        "'NO_CHANGE','2026-12-07T06:00:00+08:00','{}','2026-12-07T06:00:01+00:00')")
    c.execute(
        "INSERT INTO market_wake_event VALUES('w2','live','600176.SH','opening_behavior_v1','k',"
        "'ENTRY_ZONE_TOUCHED','2026-12-07T06:01:00+08:00','{}','2026-12-07T06:01:01+00:00')")
    c.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json)"
        " VALUES('2026-12-07T06:00:02+00:00','live_review','trader_veto','{}')")
    c.commit()
    return c


def test_funnel_summary_marks_uncollected_as_none(conn):
    s = FD.summary(conn, "2026-12-07")
    st = s["stages"]
    assert st["discovery_saved"] == 1
    assert st["feature_ready"] == 2
    assert st["wake"] == 2 and st["veto"] == 1
    for k in ("fetch", "parse", "filter_drop", "universe", "active_quote_pool", "approve"):
        assert st[k] is None, k
    assert "filter_drop" in s["notes"]


def test_render_output(conn):
    out = FD.render(conn, "2026-12-07")
    assert "漏斗诊断 2026-12-07" in out and "feature_ready" in out


def test_no_change_marked_as_scheduler(conn):
    kinds = {w["wake_reason"]: w["kind"] for w in trader_activity(conn)["wakes"]}
    assert kinds["NO_CHANGE"] == "scheduler"
    assert kinds["ENTRY_ZONE_TOUCHED"] == "trader"
