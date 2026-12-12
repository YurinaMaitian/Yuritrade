"""v222：快讯跨源同题去重（flash_duplicate_suppressed）。

实案：芯源微"科创半导体ETF华夏增持至7.29%"财联社 09:19 与东财 09:23 各推一次，
LLM 跟着烧双份。判重口径：标题 bigram Jaccard ≥0.6 vs 当日已直推标题。
"""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_assistant import db as madb
from market_assistant import flash_alert


@pytest.fixture()
def conn(tmp_path):
    c = madb.open_db(tmp_path / "assistant.db")
    c.row_factory = sqlite3.Row
    yield c
    c.close()


def test_title_similar_cross_source_dup():
    a = "芯源微：科创半导体ETF华夏增持至7.29%"
    assert flash_alert._title_similar(a, "芯源微: 科创半导体ETF华夏增持至7.29%")
    assert flash_alert._title_similar(a, a + "（补充）")
    assert not flash_alert._title_similar(a, "上交所终止中电防务发行上市审核")


def test_today_pushed_titles_extraction(conn):
    # v235.1：种子日期必须相对"今天"——写死绝对日期的次日起即失效（v210 纪律第七案）
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).strftime("%Y-%m-%dT09:00:00Z")
    body = "芯源微：增持" + chr(10) + "详情"
    conn.execute("INSERT INTO notification(notif_id, channel, title, body, dedup_key,"
                 " priority, status, attempts, created_at) VALUES('n1','qq:strategy',"
                 " '[快讯直推|P1] 旧',?,'d1','p1','sent',0,?)", (body, today))
    assert flash_alert._today_pushed_titles(conn) == ["芯源微：增持"]
