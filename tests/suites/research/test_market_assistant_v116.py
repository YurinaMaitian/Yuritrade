"""v116 回归：深研 prompt 富化 + 空 deep 可重研 + 确定性情报摘要。"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import db as madb
from market_assistant import event_cards, nightly_screen
from market_assistant.scripts.universe_seed import CREATE_INSTRUMENT


class _FakeAnalyzer:
    def __init__(self):
        self.prompts = []

    def analyze(self, purpose, prompt, schema=None):
        self.prompts.append(prompt)
        return _Ok()


class _Ok:
    ok = True
    structured = {
        "support": ["具体论据A"],
        "against": ["具体风险B"],
        "unknowns": [],
        "tomorrow_triggers": ["触发条件C"],
        "invalidations": ["失效条件D"],
    }


@pytest.fixture
def conn(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.executescript(CREATE_INSTRUMENT)
    event_cards.ensure_table(c)
    c.execute(
        "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
        " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
        " retrieved_at) VALUES(?,?,?,?,?,?,?,?,?)",
        ("d1", "l2_flash", "0.1.3", "ths", "s1", "中国巨石：电子布涨价 10%", "h1",
         "2026-12-08T01:00:00", "2026-12-08T01:00:00"))
    c.execute(
        "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
        " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
        " retrieved_at) VALUES(?,?,?,?,?,?,?,?,?)",
        ("d2", "l2_flash", "0.1.3", "ths", "s2", " unrelated 别的公司新闻 ", "h2",
         "2026-12-08T01:00:00", "2026-12-08T01:00:00"))
    c.execute(
        "INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
        " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
        " retrieved_at) VALUES(?,?,?,?,?,?,?,?,?)",
        ("d3", "l2_flash", "0.1.3", "ths", "s3", "600176 获北美大额订单", "h3",
         "2026-12-08T01:00:00", "2026-12-08T01:00:00"))
    c.execute(
        "INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
        " importance, actionability, wake_status, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("c1", "d1", "中国巨石电子布涨价", "电子布提价传导覆铜板成本", "why",
         "watch", "high", "watch", "archived", "2026-12-08T02:00:00"))
    c.execute(
        "INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
        " importance, actionability, wake_status, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("c3", "d3", "600176大额订单", "获北美客户订单", "why",
         "watch", "medium", "watch", "archived", "2026-12-08T03:00:00"))
    c.execute(
        "INSERT INTO candidate_list(list_date, source, symbol, rank, note)"
        " VALUES(?,?,?,?,?)",
        ("2026-12-08", "nightly_screen", "600176.SH", 1,
         json.dumps({"name": "中国巨石", "均线": "MA5>MA20", "deep": {}},
                    ensure_ascii=False)))
    c.commit()
    return c


def test_intel_digest_matches_and_excludes(conn):
    digest = nightly_screen._intel_digest(conn, "600176.SH", "中国巨石")
    assert len(digest) == 2
    by_title = {x["title"]: x for x in digest}
    assert by_title["中国巨石：电子布涨价 10%"]["importance"] == "high"
    assert "600176 获北美大额订单" in by_title


def test_intel_digest_empty_name_only_code(conn):
    # v236.4：v118 换 matcher 心脏后契约=词表 instrument.name+code6（文档字符串
    # 确立）；空 name 参数走证券库兜底 → d1 按代码命中、d2 按名称命中，双通道
    digest = nightly_screen._intel_digest(conn, "600176.SH", "")
    assert len(digest) == 2
    themes = [d["theme"] for d in digest]
    assert any("600176" in t for t in themes)      # 代码通道
    assert any("电子布" in t for t in themes)      # 名称通道（证券库兜底）
    assert digest[0]["title"] == "600176 获北美大额订单"
    assert nightly_screen._intel_digest(conn, "000001.SZ", "不存在的公司") == []


def test_prompt_enriched_with_name_reasons_intel(conn):
    az = _FakeAnalyzer()
    summary = nightly_screen.deep_research(conn, az, "2026-12-08", limit=20)
    assert summary["deep_done"] == 1 and summary["intel"] == 2
    p = az.prompts[0]
    assert "中国巨石" in p and "600176.SH" in p
    assert "MA5>MA20" in p                    # 入选原因进了 prompt
    assert "电子布涨价" in p                   # 库内资讯进了 prompt
    assert "空泛套话" in p                   # 反套话纪律在
    note = json.loads(conn.execute(
        "SELECT note FROM candidate_list WHERE list_date='2026-12-08'"
        " AND symbol='600176.SH' AND source='nightly_screen'").fetchone()[0])
    assert note["deep"]["intel_n"] == 2
    assert note["deep"]["support"] == ["具体论据A"]


def test_empty_deep_dict_reruns(conn):
    az = _FakeAnalyzer()
    nightly_screen.deep_research(conn, az, "2026-12-08", limit=20)
    # 再来一次：deep 非空 → 跳过；把 deep 清空成 {} → 必须重研
    conn.execute(
        "UPDATE candidate_list SET note=? WHERE list_date='2026-12-08'"
        " AND symbol='600176.SH' AND source='nightly_screen'",
        (json.dumps({"name": "中国巨石", "deep": {}}, ensure_ascii=False),))
    conn.commit()
    s2 = nightly_screen.deep_research(conn, az, "2026-12-08", limit=20)
    assert s2["deep_done"] == 1 and s2["skipped"] == 0
    s3 = nightly_screen.deep_research(conn, az, "2026-12-08", limit=20)
    assert s3["skipped"] == 1 and s3["deep_done"] == 0
