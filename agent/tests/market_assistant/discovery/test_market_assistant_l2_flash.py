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


def test_em_blocked_archived_with_flag(conn):
    """v74 原始先归档（规划拍板）：被拦条目入库标 blocked，展示/简报查询侧排除——
    不再静默丢弃（'过滤发生在归档前=永远不知道漏了什么'）。"""
    stats = l2_flash.poll_flash(conn, fetch=lambda u: EM_FIXTURE, sources=("em",))
    assert stats["em"]["new"] == 2 and stats["em"]["blocked"] == 1
    assert stats["em"].get("archived_blocked") == 1
    rows = {r["title"]: (r["filter_flags"] or "") for r in
            conn.execute("SELECT title, filter_flags FROM discovery_item")}
    assert "娱乐圈某明星官宣恋情" in rows                  # 原始先归档：入库
    assert '"blocked":1' in rows["娱乐圈某明星官宣恋情"].replace(" ", "")
    assert '"blocked":0' in rows["算力租赁订单落地"].replace(" ", "")
    vis = [r["title"] for r in conn.execute(
        "SELECT title FROM discovery_item"
        " WHERE filter_flags NOT LIKE '%\"blocked\":1%'")]   # 展示侧口径
    assert "娱乐圈某明星官宣恋情" not in vis
    assert "央行今日开展5000亿元MLF操作" in rows          # 无 url 也可入库


def test_em_idempotent(conn):
    f = lambda u: EM_FIXTURE
    l2_flash.poll_flash(conn, fetch=f, sources=("em",))
    stats = l2_flash.poll_flash(conn, fetch=f, sources=("em",))
    # v74：被拦条目也入库 → 第二轮三条全部 seen（含 archived_blocked 的那条）
    assert stats["em"]["new"] == 0 and stats["em"]["seen"] == 3


def test_fetch_error_visible(conn):
    def boom(u):
        raise RuntimeError("network down")
    stats = l2_flash.poll_flash(conn, fetch=boom, sources=("em",))
    assert stats["em"]["error"] == 1 and stats["em"]["new"] == 0

def test_em_cross_column_dedupe(conn, monkeypatch):
    """v59：同一事件在不同栏目 code 不同、标题相同 → 只入一次。"""
    monkeypatch.setattr(l2_flash, "EM_FAST_COLUMNS", "101,103")

    def stub(url):
        if "fastColumn=103" in url:
            return json.dumps({"code": "1", "data": {"fastNewsList": [
                {"code": "a1", "summary": "电连技术回应量子计算布局", "showTime": 1},
                {"code": "a2", "summary": "【午盘播报】沪指收涨", "showTime": 2}]}})
        return json.dumps({"code": "1", "data": {"fastNewsList": [
            {"code": "b1", "summary": "【午盘播报】沪指收涨", "showTime": 2},
            {"code": "b2", "summary": "港股恒指午盘涨逾1%", "showTime": 3}]}})

    stats = l2_flash.poll_flash(conn, fetch=stub, sources=("em",))
    assert stats["em"]["new"] == 3, stats   # 同题两栏目去重后 3 条
