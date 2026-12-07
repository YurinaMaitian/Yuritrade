"""v57 l2_flash：东财快讯适配 + 黑名单 continue 回归 + 失败可见化。"""

import json
import sqlite3

import pytest

from src.market_assistant import l2_flash

# 真实响应结构（2026-12-07 服务器 curl 实测）：fastNewsList 大写 N，标题在 summary
EM_FIXTURE = json.dumps({
    "code": "1", "message": "success",
    "data": {"fastNewsList": [
        {"code": "2-1", "summary": "<em>算力租赁</em>订单落地", "showTime": 1760000000000,
         "url": "https://example.com/1"},
        {"code": "2-2", "summary": "娱乐圈某明星官宣恋情", "showTime": 1760000001000,
         "url": "https://example.com/2"},
        {"code": "2-3", "summary": "央行今日开展5000亿元MLF操作", "showTime": 1760000002000},
    ]}})


@pytest.fixture
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "l2.db")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE discovery_item(
        discovery_id TEXT PRIMARY KEY, adapter_id TEXT, adapter_version TEXT,
        route_id TEXT, source_item_id TEXT, canonical_url TEXT, title TEXT,
        raw_payload_hash TEXT, source_published_at TEXT, first_seen_at TEXT,
        retrieved_at TEXT, official_event_id TEXT,
        fact_status TEXT DEFAULT 'unverified', coverage_flags TEXT DEFAULT '{}',
        UNIQUE(adapter_id, source_item_id))""")
    return c


def test_em_parse_and_blocklist_continue(conn):
    stats = l2_flash.poll_flash(conn, fetch=lambda u: EM_FIXTURE, sources=("em",))
    assert stats["em"]["new"] == 2 and stats["em"]["blocked"] == 1
    titles = [r["title"] for r in conn.execute("SELECT title FROM discovery_item")]
    assert "娱乐圈某明星官宣恋情" not in titles          # v57 回归点：被拦不得入库
    assert "算力租赁订单落地" in titles                    # <em> 标签已剥离
    assert "央行今日开展5000亿元MLF操作" in titles       # 无 url 也可入库


def test_em_idempotent(conn):
    f = lambda u: EM_FIXTURE
    l2_flash.poll_flash(conn, fetch=f, sources=("em",))
    stats = l2_flash.poll_flash(conn, fetch=f, sources=("em",))
    assert stats["em"]["new"] == 0 and stats["em"]["seen"] == 2


def test_fetch_error_visible(conn):
    def boom(u):
        raise RuntimeError("network down")
    stats = l2_flash.poll_flash(conn, fetch=boom, sources=("em",))
    assert stats["em"]["error"] == 1 and stats["em"]["new"] == 0
