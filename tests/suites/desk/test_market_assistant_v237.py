"""v237：盯仓面板数据源（lw.position_reviews）。"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import db as madb
from market_assistant import live_workbench as lw


@pytest.fixture()
def conn(tmp_path):
    c = madb.open_db(tmp_path / "assistant.db")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS position_daily_review(
        review_id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, symbol TEXT,
        account_type TEXT, quantity INTEGER, cost REAL, payload_json TEXT,
        facts_delta_json TEXT, watch_level TEXT, model TEXT,
        prompt_version TEXT, created_at TEXT,
        UNIQUE(day, symbol, account_type))""")
    c.commit()
    yield c
    c.close()


def _row(day, sym, acc, watch, payload):
    return (day, sym, acc, 500, 12.5, json.dumps(payload, ensure_ascii=False),
            "{}", watch, "stub", "v1", "t")


def test_latest_day_only_and_high_first(conn):
    p_ok = {"facts_delta": "无", "still_holding_reason": "锚点在",
            "counter_evidence": "量缩", "exit_review": "未触发",
            "flat_view": "不买", "position_view": "持有"}
    p_high = {"facts_delta": "客户砍单", "still_holding_reason": "待复核",
              "counter_evidence": "比例未明", "exit_review": "跌破成本下浮10%",
              "flat_view": "回避", "position_view": "减仓观察"}
    conn.execute("INSERT INTO position_daily_review VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?)",
                 _row("2026-12-11", "000823.SZ", "paper", "ok", p_ok))
    conn.execute("INSERT INTO position_daily_review VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?)",
                 _row("2026-12-12", "600176.SH", "real", "high", p_high))
    conn.execute("INSERT INTO position_daily_review VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?)",
                 _row("2026-12-12", "000823.SZ", "paper", "ok", p_ok))
    conn.commit()
    rows = lw.position_reviews(conn)
    assert len(rows) == 2 and all(r["day"] == "2026-12-12" for r in rows)
    assert rows[0]["symbol"] == "600176.SH" and rows[0]["watch_level"] == "high"
    assert rows[0]["facts_delta"] == "客户砍单"
    assert rows[0]["counter_evidence"] == "比例未明"
    assert rows[0]["flat_view"] == "回避" and rows[0]["position_view"] == "减仓观察"
    assert rows[0]["account_type"] == "real" and rows[0]["quantity"] == 500


def test_missing_table_quiet(conn):
    conn.execute("DROP TABLE position_daily_review")
    assert lw.position_reviews(conn) == []


def test_empty_table_quiet(conn):
    assert lw.position_reviews(conn) == []
