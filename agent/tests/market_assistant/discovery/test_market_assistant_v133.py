"""v133 回归：卡片自动抽关系（proposed+7日去重）。"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import event_cards


def _conn(tmp_path):
    c = sqlite3.connect(tmp_path / "t.db")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE discovery_item(discovery_id TEXT PRIMARY KEY,
        adapter_id TEXT, adapter_version TEXT, route_id TEXT, source_item_id TEXT,
        canonical_url TEXT, title TEXT, raw_payload_hash TEXT, source_published_at TEXT,
        first_seen_at TEXT, retrieved_at TEXT, official_event_id TEXT, fact_status TEXT,
        coverage_flags TEXT, triage TEXT, filter_flags TEXT)""")
    event_cards.ensure_table(c)
    return c


class _O:
    ok = True


class _Az:
    def analyze(self, purpose, prompt, schema=None):
        assert "relations" in json.dumps(schema)
        o = _O()
        o.structured = {"theme": "生益科技涨价", "what": "w", "why": "受益", "watch": "k",
                        "relations": [{"from": "生益科技", "to": "中国巨石",
                                       "type": "upstream", "product": "电子布"}]}
        return o


def test_card_relations_proposed_and_dedup(tmp_path):
    c = _conn(tmp_path)
    for did in ("d1", "d2"):
        c.execute("INSERT INTO discovery_item(discovery_id,adapter_id,adapter_version,"
                  "route_id,source_item_id,title,raw_payload_hash,first_seen_at,retrieved_at,"
                  "triage) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (did, "l2_flash", "0.1.3", "ths", "s" + did, "标题", "h",
                   "2026-12-08T01:00:00", "2026-12-08T01:00:00", "{}"))
    c.commit()
    item = {"discovery_id": "d1", "title": "生益科技覆铜板涨价通知",
            "content": "涨价函内容", "triage": "{}"}
    cid = event_cards.interpret(c, _Az(), item, "2026-12-08T10:00:00")
    assert cid
    rels = c.execute("SELECT * FROM relation").fetchall()
    assert len(rels) == 1 and rels[0]["status"] == "proposed"
    assert rels[0]["created_by"] == "event_card" and rels[0]["product"] == "电子布"
    item2 = {"discovery_id": "d2", "title": "生益科技覆铜板涨价通知",
             "content": "涨价函内容", "triage": "{}"}
    event_cards.interpret(c, _Az(), item2, "2026-12-08T10:05:00")
    assert c.execute("SELECT COUNT(*) FROM relation").fetchone()[0] == 1   # 7 日去重
