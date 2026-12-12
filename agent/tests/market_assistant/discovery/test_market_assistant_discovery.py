"""v5 §4.8/§17 发现层：DailyHotApi 白名单/幂等/不增事实数/单路由容错。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant.discovery import (
    ADAPTER_ID, DiscoveryError, _default_fetch, fetch_discovery)


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _fetcher(route: str):
    data = {
        "weibo": {"data": [
            {"id": "w1", "title": "某公司中标3.5亿大单", "url": "http://x/1"},
            {"id": "w2", "title": "另一中标传闻", "url": "http://x/2"}]},
        "zhihu": {"data": [{"id": "z1", "title": "行业涨价讨论",
                            "url": "http://x/3"}]},
    }
    if route not in data:
        raise RuntimeError("404")
    return data[route]


def test_routes_whitelisted_only(tmp_path):
    """白名单外路由不出现在库里；只跑 weibo。"""
    c = _conn(tmp_path)
    r = fetch_discovery(c, fetcher=_fetcher, routes=("weibo",))
    assert r["new"] == 2 and r["seen"] == 0
    routes = {row["route_id"] for row in c.execute("SELECT route_id FROM discovery_item")}
    assert routes == {"weibo"}


def test_idempotent_and_no_double_count(tmp_path):
    """SRC-006：重复发现不新增事实计数，同 source_item_id 幂等跳过。"""
    c = _conn(tmp_path)
    r1 = fetch_discovery(c, fetcher=_fetcher, routes=("weibo", "zhihu"))
    assert r1["new"] == 3
    r2 = fetch_discovery(c, fetcher=_fetcher, routes=("weibo", "zhihu"))
    assert r2["new"] == 0 and r2["seen"] == 3
    n = c.execute("SELECT COUNT(*) FROM discovery_item").fetchone()[0]
    assert n == 3                     # 总数不变：热榜重复只算传播


def test_unverified_by_default(tmp_path):
    """SRC-001：无官方原文追溯 → fact_status 保持 unverified。"""
    c = _conn(tmp_path)
    fetch_discovery(c, fetcher=_fetcher, routes=("zhihu",))
    rows = c.execute("SELECT fact_status, official_event_id FROM discovery_item").fetchall()
    assert all(r["fact_status"] == "unverified" and r["official_event_id"] is None
               for r in rows)


def test_single_route_failure_isolated(tmp_path):
    """SRC-008：单路由挂了不影响其他路由。"""
    c = _conn(tmp_path)
    def bad(route):
        if route == "weibo":
            raise RuntimeError("route down")
        return _fetcher(route)
    r = fetch_discovery(c, fetcher=bad, routes=("weibo", "zhihu"))
    assert r["errors"] == 1 and r["new"] == 1
    routes = {row["route_id"] for row in c.execute("SELECT route_id FROM discovery_item")}
    assert routes == {"zhihu"}


def test_missing_base_url_raises(tmp_path):
    """未自部署时明确报错（不静默、不伪造数据）。"""
    import os
    old = os.environ.pop("DAILYHOT_BASE_URL", None)
    try:
        import pytest
        with pytest.raises(DiscoveryError):
            _default_fetch("weibo")
    finally:
        if old:
            os.environ["DAILYHOT_BASE_URL"] = old


def test_payload_hash_stable(tmp_path):
    """raw_payload_hash 对相同内容稳定（内容寻址，后续可追溯）。"""
    c = _conn(tmp_path)
    fetch_discovery(c, fetcher=_fetcher, routes=("weibo",))
    h1 = c.execute("SELECT raw_payload_hash FROM discovery_item LIMIT 1").fetchone()[0]
    c2 = _conn(tmp_path / "b" if False else tmp_path)
    c.execute("DELETE FROM discovery_item")
    fetch_discovery(c, fetcher=_fetcher, routes=("weibo",))
    h2 = c.execute("SELECT raw_payload_hash FROM discovery_item LIMIT 1").fetchone()[0]
    assert h1 == h2 and len(h1) == 64
