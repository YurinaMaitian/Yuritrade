"""R2-步骤3：TimeGate（TIME-002/003/004 + §8.1 stale）与关系可知期（REL-002 扩展）。"""
from decimal import Decimal
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.timegate import TimeGate, MissingAsOfError, FutureDataError
from src.market_assistant import relations as ma_rel

CAL = [("2026-12-03", 1), ("2026-12-04", 1), ("2026-12-05", 0),
       ("2026-12-06", 0), ("2026-12-07", 1)]   # 周五/周末/周一


@pytest.fixture
def gate(tmp_path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    for d, o in CAL:
        ma_db.insert_calendar_day(conn, d, "cn_a", bool(o), "manual_fixture")
    conn.execute(
        "INSERT INTO official_document(doc_id, source_id, source_url, sha256, path,"
        " content_type, published_at, title, fetched_at, dedup_key) VALUES"
        " (?,?,?,?,?,?,?,?,?,?)",
        ("doc-x", "fixture", "http://x/t", "c" * 64, str(tmp_path / "t.html"),
         "text/html", "2026-12-01", "t", ma_db.utcnow(), "dk-time"))
    conn.commit()
    for eid in ("ev-A", "ev-B", "ev-C"):
        conn.execute(
            "INSERT INTO document_event(event_id, doc_id, symbol, event_type, importance,"
            " half_life_minutes, title, published_at, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (eid, "doc-x", None, "policy", "normal", 4320, eid, "2026-12-01", ma_db.utcnow()))
    conn.commit()
    yield conn, TimeGate(conn)
    conn.close()


# ---- TIME-003：缺 as_of fail-closed + 审计 ----
def test_time003_missing_as_of_fail_closed(gate):
    conn, g = gate
    with pytest.raises(MissingAsOfError):
        g.require_as_of("documents", None)
    with pytest.raises(MissingAsOfError):
        g.check_not_future("events", "2026-12-04T10:00:00", None)
    actions = [r["action"] for r in conn.execute("SELECT action FROM audit_log").fetchall()]
    assert "timegate_missing_as_of" in actions


# ---- TIME-003b：未来数据阻断 ----
def test_time003_future_data_blocked(gate):
    conn, g = gate
    g.check_not_future("events", "2026-12-04T10:00:00", "2026-12-04")   # 当天可过
    with pytest.raises(FutureDataError):
        g.check_not_future("events", "2026-12-05T09:00:00", "2026-12-04")
    row = conn.execute(
        "SELECT * FROM audit_log WHERE action='timegate_future_blocked'").fetchone()
    assert row is not None and "2026-12-05" in row["detail_json"]


# ---- TIME-002：下一开市日（绝不 date+1） ----
def test_time002_next_session(gate):
    conn, g = gate
    assert g.next_session("2026-12-04") == "2026-12-07"   # 周五 → 下周一
    assert g.next_session("2026-12-07") is None           # 日历无记录 → None（fail-closed）
    assert g.previous_session("2026-12-07") == "2026-12-04"


# ---- TIME-004：盘后/非交易日公告 → 当晚可复盘不可成交 ----
def test_time004_after_hours_review_only(gate):
    conn, g = gate
    assert g.announcement_permission("2026-12-04T14:30:00+08:00") == "tradable"
    assert g.announcement_permission("2026-12-04T20:00:00+08:00") == "review_only"   # 盘后
    assert g.announcement_permission("2026-12-05T10:00:00+08:00") == "review_only"   # 周六


# ---- §8.1：行情 stale 判据（3×周期+5 秒） ----
def test_quote_stale_rule(gate):
    conn, g = gate   # interval=15s → 阈值 50s
    base = "2026-12-04T09:30:00+08:00"
    assert g.quote_stale(base, "2026-12-04T09:30:40+08:00") is False
    assert g.quote_stale(base, "2026-12-04T09:30:51+08:00") is True


# ---- REL-002 扩展：known_from/known_to 可知期 + as-of 传导 ----
def test_rel002_known_window_asof(gate):
    conn, g = gate
    ma_rel.propose_relation(conn, "ev-A", "ev-B", "supply_chain", Decimal("0.8"),
                            reviewer="u", known_from="2026-12-01", known_to="2026-12-03")
    ma_rel.propose_relation(conn, "ev-B", "ev-C", "supply_chain", Decimal("0.6"),
                            reviewer="u", known_from="2026-12-01")
    # as_of 在可知期内：正常传导
    assert ma_rel.affected_events(conn, "ev-A", as_of="2026-12-02") == {"ev-B": 1, "ev-C": 2}
    # as_of 等于 known_to：已不可知（半开区间）
    assert ma_rel.affected_events(conn, "ev-A", as_of="2026-12-03") == {}
    # 缺省 as_of（当前）→ A→B 边已过期，只剩 B→C 从 B 出发不可达 A
    assert ma_rel.affected_events(conn, "ev-A", as_of="2026-12-10") == {}
