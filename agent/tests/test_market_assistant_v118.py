"""v118 回归：统一匹配器（instrument 词表/TTL 缓存/消费方接线）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_assistant import db as madb
from market_assistant import event_cards, issue_tracker, matcher, nightly_screen
from market_assistant.scripts.universe_seed import CREATE_INSTRUMENT

DISCOVERY_DDL = """CREATE TABLE IF NOT EXISTS discovery_item(
 discovery_id TEXT PRIMARY KEY, adapter_id TEXT, adapter_version TEXT,
 route_id TEXT, source_item_id TEXT, canonical_url TEXT, title TEXT,
 raw_payload_hash TEXT, source_published_at TEXT, first_seen_at TEXT,
 retrieved_at TEXT, official_event_id TEXT, fact_status TEXT,
 coverage_flags TEXT);"""


@pytest.fixture
def conn(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.executescript(CREATE_INSTRUMENT)
    c.executescript(DISCOVERY_DDL)
    event_cards.ensure_table(c)
    issue_tracker.ensure_tables(c)
    c.execute(
        "INSERT INTO instrument(symbol, code6, name, exchange, is_etf, is_st,"
        " list_status) VALUES(?,?,?,?,0,0,'L')",
        ("600176.SH", "600176", "中国巨石", "SH"))
    c.commit()
    return c


def test_symbol_terms_and_match(conn):
    matcher.refresh_cache()
    terms = matcher.symbol_terms(conn, "600176.SH")
    assert terms[0] == "中国巨石"          # 长词优先
    assert "600176" in terms
    assert matcher.match("中国巨石：电子布涨价", terms)
    assert not matcher.match("完全无关的新闻", terms)
    assert matcher.symbol_terms(conn, "600176.SH") is terms  # TTL 缓存同对象


def test_symbol_terms_fallback_no_instrument(conn):
    matcher.refresh_cache()
    terms = matcher.symbol_terms(conn, "000001.SZ")
    assert terms == ["000001"]


def test_intel_digest_uses_matcher(conn):
    matcher.refresh_cache()
    for cid, title, what in (("c1", "巨石集团提价", "电子布涨价"),):
        conn.execute(
            "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
            " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
            " retrieved_at) VALUES(?,?,?,?,?,?,?,?,?)",
            ("d_" + cid, "l2_flash", "0.1.3", "ths", "s1", title, "h",
             "2026-12-08T01:00:00", "2026-12-08T01:00:00"))
        conn.execute(
            "INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
            " importance, actionability, wake_status, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (cid, "d_" + cid, "电子布", what, "w", "w", "high", "watch",
             "archived", "2026-12-08T02:00:00"))
    # 标题是"巨石集团"（非全称"中国巨石"）——当前词表不含简称，不匹配（诚实边界）；
    # 带全称/代码的必须命中：
    conn.execute(
        "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
        " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
        " retrieved_at) VALUES(?,?,?,?,?,?,?,?,?)",
        ("d2", "l2_flash", "0.1.3", "ths", "s2", "600176 龙虎榜", "h2",
         "2026-12-08T01:00:00", "2026-12-08T01:00:00"))
    conn.execute(
        "INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
        " importance, actionability, wake_status, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("c2", "d2", "600176", "龙虎榜净买入", "w", "w", "high", "watch",
         "archived", "2026-12-08T02:00:00"))
    d = nightly_screen._intel_digest(conn, "600176.SH", "中国巨石")
    titles = {x["title"] for x in d}
    assert "600176 龙虎榜" in titles       # 代码命中


def test_match_open_issues_symbol_channel(conn):
    matcher.refresh_cache()
    iid = issue_tracker.create_issue(conn, "无关议题名", actor="user", symbol="600176.SH")
    hits = issue_tracker.match_open_issues(conn, "午后 600176 直线拉升")
    assert any(h["issue_id"] == iid for h in hits)
