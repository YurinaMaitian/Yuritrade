"""v45：发现层屏蔽词——娱乐圈过滤 + 金融内容不误伤 + 可配置。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant.discovery import (
    DEFAULT_BLOCK_KEYWORDS, fetch_discovery, is_blocked, is_relevant)


def test_default_blocklist_covers_entertainment():
    assert is_blocked("某明星被曝新恋情，粉丝脱粉")
    assert is_blocked("电影票房破十亿，红毯造型引热议")
    assert not is_blocked("11月30日以来新增融资买入额1900亿元")
    assert not is_blocked("PET产业链价格上行，相关公司或受益")
    assert not is_blocked("央行开展5000亿元MLF操作")


def test_blocklist_configurable(tmp_path):
    import os
    old = os.environ.get("DISCOVERY_BLOCK_KEYWORDS")
    try:
        os.environ["DISCOVERY_BLOCK_KEYWORDS"] = "哪吒,比特币"
        assert is_blocked("哪吒票房创新高")
        assert not is_blocked("某明星被曝新恋情")
    finally:
        if old is None:
            os.environ.pop("DISCOVERY_BLOCK_KEYWORDS", None)
        else:
            os.environ["DISCOVERY_BLOCK_KEYWORDS"] = old
    assert "明星" in DEFAULT_BLOCK_KEYWORDS


def test_fetch_drops_blocked(tmp_path):
    c = ma_db.open_db(tmp_path / "t.db")
    def fake(route):
        return {"data": [
            {"id": "1", "title": "某明星新综艺官宣"},
            {"id": "2", "title": "半导体板块午后走强"},
        ]}
    r = fetch_discovery(c, fetcher=fake, routes=("weibo",))
    assert r["new"] == 1 and r["blocked"] == 1
    rows = c.execute("SELECT title FROM discovery_item").fetchall()
    assert len(rows) == 1 and "半导体" in rows[0]["title"]


def test_allowlist_keeps_only_finance():
    """v47 白名单：财经保留，社会百态/游戏/体育全部丢弃。"""
    assert is_relevant("半导体板块午后走强")
    assert is_relevant("央行今日开展5000亿元MLF操作")
    assert is_relevant("创业板指涨逾2% 算力概念领涨")
    assert not is_relevant("高铁一等座女子脱鞋翘餐桌板")
    assert not is_relevant("KPL奇妙夜精彩瞬间")
    assert not is_relevant("广东省考行测答案出炉")


def test_blocklist_mode_reverts(tmp_path=None):
    """DISCOVERY_MODE=blocklist 时 is_relevant 恒真（旧行为）。"""
    import os
    old = os.environ.get("DISCOVERY_MODE")
    try:
        os.environ["DISCOVERY_MODE"] = "blocklist"
        assert is_relevant("任何标题都通过")
    finally:
        if old is None:
            os.environ.pop("DISCOVERY_MODE", None)
        else:
            os.environ["DISCOVERY_MODE"] = old


def test_fetch_allowlist_drops_social(tmp_path):
    """端到端：娱乐被黑名单挡、社会新闻被白名单挡、财经双关双留。"""
    c = ma_db.open_db(tmp_path / "t.db")
    def fake(route):
        return {"data": [
            {"id": "1", "title": "某明星新综艺官宣"},           # 黑名单
            {"id": "2", "title": "高铁脱鞋女子引发热议"},        # 白名单
            {"id": "3", "title": "算力板块领涨 北向资金净流入"},  # 保留
        ]}
    r = fetch_discovery(c, fetcher=fake, routes=("weibo",))
    assert r["new"] == 1 and r["blocked"] == 2
