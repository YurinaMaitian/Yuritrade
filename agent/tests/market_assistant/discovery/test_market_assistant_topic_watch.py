"""议题跟踪：跨平台轮询 / 状态机纪律 / 市场反应升级 / 无文本信号路径。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant.topic_watch import (
    TopicError, active_topics, create_topic, get_topic, run_topic, transition)


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _fake_fetch(url: str) -> str:
    if "xueqiu.com" in url:
        return ('{"target":"status","title":"黄仁勋今晚回归","link":"/222/333"},'
                '{"target":"status","title":"NVDA供应链梳理","link":"/222/444"}')
    if "eastmoney" in url:
        return json.dumps({"QuotationCodeTable": {"Data": [
            {"Code": "g1", "Name": "算力板块异动讨论", "Url": "http://guba/1"}]}})
    if "bilibili" in url:
        return json.dumps({"data": {"result": [
            {"bvid": "BV1", "title": "英伟达风波全梳理", "author": "up1", "play": 100}]}})
    return "{}"


def test_topic_roundtrip_multi_platform(tmp_path):
    """议题驱动三平台轮询，全部落 discovery_item 且 unverified。"""
    c = _conn(tmp_path)
    tid = create_topic(c, "英伟达中国风波",
                       ["英伟达", "NVIDIA", "黄仁勋", "Jensen Huang"],
                       ["300308.SZ", "300502.SZ"])
    stats = run_topic(c, tid, fetch=_fake_fetch)
    assert stats["xueqiu"]["new"] == 2
    assert stats["guba"]["new"] == 1
    assert stats["bilibili"]["new"] == 1
    rows = c.execute("SELECT * FROM discovery_item WHERE adapter_id='social'").fetchall()
    assert len(rows) == 4
    assert all(r["fact_status"] == "unverified" for r in rows)
    # 覆盖标记带平台+查询词（可追溯是哪条词命中的）
    flags = json.loads(rows[0]["coverage_flags"])
    assert flags["platform"] in ("xueqiu", "guba", "bilibili")
    # 幂等：第二轮全 seen
    stats2 = run_topic(c, tid, fetch=_fake_fetch)
    assert sum(s["new"] for s in stats2.values()) == 0


def test_state_machine_discipline(tmp_path):
    """状态机纪律：confirmed/denied 必须挂官方事件版本（RUM-006）。"""
    c = _conn(tmp_path)
    tid = create_topic(c, "传闻X", ["关键词"])
    with pytest.raises(TopicError):
        transition(c, tid, "confirmed", "群里都这么说")     # 无官方证据拒翻
    transition(c, tid, "reacted", "A股关联标的午盘拉升，量异动",
               evidence_event_id=None)
    assert get_topic(c, tid).priority == "p1"            # 市场反应升级
    transition(c, tid, "confirmed", "晚间官方公告证实",
               evidence_event_id="ev-official-1")
    assert get_topic(c, tid).status == "confirmed"
    with pytest.raises(TopicError):
        transition(c, tid, "reacted", "回退不允许")        # confirmed 不可逆


def test_resolved_refire(tmp_path):
    """resolved 议题可因二次发酵重启（新版本链语义）。"""
    c = _conn(tmp_path)
    tid = create_topic(c, "议题Y", ["词"])
    transition(c, tid, "denied", "官方澄清", evidence_event_id="ev-1")
    transition(c, tid, "resolved", "冷却")
    transition(c, tid, "active", "同议题新版本出现")
    assert get_topic(c, tid).status == "active"


def test_active_topics_listing(tmp_path):
    c = _conn(tmp_path)
    t1 = create_topic(c, "活跃议题", ["a"])
    t2 = create_topic(c, "已冷却", ["b"])
    transition(c, t1, "reacted", "异动")
    transition(c, t2, "resolved", "无后续发酵")
    ts = active_topics(c)
    assert [t.title for t in ts] == ["活跃议题"] and ts[0].priority == "p1"
