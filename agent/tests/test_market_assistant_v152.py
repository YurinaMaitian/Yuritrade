"""v152 回归：RSS 一手源适配器。"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_assistant import rss_poller
import market_assistant.db as madb

RSS_XML = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>t</title>
<item><title>央行开展5000亿元MLF操作</title><link>http://e.gov/a</link></item>
</channel></rss>"""


@pytest.fixture
def conn(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.execute("ALTER TABLE discovery_item ADD COLUMN triage TEXT")
    c.execute("ALTER TABLE discovery_item ADD COLUMN filter_flags TEXT")
    return c


def test_parse_and_poll_and_idempotent(conn, monkeypatch):
    monkeypatch.setattr(rss_poller, "_fetch", lambda url, timeout=15: RSS_XML)
    monkeypatch.setenv("RSS_FEEDS", "gov=http://x/rss")
    out = rss_poller.poll(conn)
    assert out["saved"] == 1
    row = conn.execute("SELECT adapter_id, fact_status FROM discovery_item").fetchone()
    assert row["adapter_id"] == "rss" and row["fact_status"] == "unverified"
    assert rss_poller.poll(conn)["saved"] == 0


def test_source_failure_isolated(conn, monkeypatch):
    def _bad(url, timeout=15):
        raise RuntimeError("boom")
    monkeypatch.setattr(rss_poller, "_fetch", _bad)
    monkeypatch.setenv("RSS_FEEDS", "a=http://x,b=http://y")
    out = rss_poller.poll(conn)
    assert out["failed"] == 2 and out["saved"] == 0
