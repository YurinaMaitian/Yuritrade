"""L2 快媒体源：同花顺快讯/财联社电报轮询，L2 分级 + 幂等 + 故障隔离。"""

from __future__ import annotations

import json
from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant.l2_flash import (
    ADAPTER, fetch_cls_telegraph, fetch_ths_flash, poll_flash)


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


THS_HTML = (
    "<html><body>"
    '<a href="https://news.10jqka.com.cn/20261205/c66312345.shtml">'
    "英伟达CEO黄仁勋 算力芯片板块大涨</a><span class=\"time\">10:25</span>"
    '<a href="https://news.10jqka.com.cn/20261205/c66312346.shtml">'
    "储能板块海外爆单 订单排到明年</a><span class=\"time\">10:18</span>"
    "</body></html>"
)

CLS_JSON = json.dumps({"data": {"roll_data": [
    {"id": "9001", "title": "美股盘前：英伟达涨超5%", "shareurl": "https://www.cls.cn/detail/9001",
     "ctime": "2026-12-05 22:00"},
    {"id": "9002", "title": "<em>美联储</em>官员释放鸽派信号", "shareurl": None,
     "ctime": "2026-12-05 21:45"}]}})


def test_ths_flash_parse(tmp_path):
    items = fetch_ths_flash(fetch=lambda u: THS_HTML, pages=1)
    assert len(items) == 2
    assert items[0]["title"] == "英伟达CEO黄仁勋 算力芯片板块大涨"
    assert items[0]["url"].startswith("https://news.10jqka.com.cn/")
    assert items[0]["ts"] == "10:25"
    assert items[0]["source"] == "同花顺快讯"


def test_cls_telegraph_parse_strips_html(tmp_path):
    items = fetch_cls_telegraph(fetch=lambda u: CLS_JSON)
    assert len(items) == 2
    assert items[0]["title"] == "美股盘前：英伟达涨超5%"
    assert "<em>" not in items[1]["title"]      # HTML 标签剥除


def test_poll_l2_tier_marked_and_idempotent(tmp_path):
    """L2 分级标 coverage_flags.tier=L2；同条目幂等跳过。"""
    c = _conn(tmp_path)
    def fake(url):
        return THS_HTML if "10jqka" in url else CLS_JSON
    r1 = poll_flash(c, fetch=fake, sources=("ths", "cls"))
    assert r1["ths"]["new"] == 2 and r1["cls"]["new"] == 2
    rows = c.execute("SELECT * FROM discovery_item WHERE adapter_id=?",
                     (ADAPTER,)).fetchall()
    assert len(rows) == 4
    flags = json.loads(rows[0]["coverage_flags"])
    assert flags["tier"] == "L2"                # 与热榜 L3=0.2 的本质区别
    assert all(r["fact_status"] == "unverified" for r in rows)
    r2 = poll_flash(c, fetch=fake, sources=("ths", "cls"))
    assert r2["ths"]["seen"] == 2 and r2["ths"]["new"] == 0


def test_single_source_failure_isolated(tmp_path):
    c = _conn(tmp_path)
    def bad(url):
        if "10jqka" in url:
            raise RuntimeError("blocked")
        return CLS_JSON
    r = poll_flash(c, fetch=bad, sources=("ths", "cls"))
    assert r["ths"]["error"] == 1 and r["cls"]["new"] == 2
