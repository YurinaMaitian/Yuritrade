"""v41：发现面板 / 单标的 K 线买卖点 / worker 快讯轮询语义。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant import live_workbench as lw


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _seed(c):
    now = ma_db.utcnow()
    for i in range(40):
        c.execute("INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high,"
                  " low, close, volume) VALUES ('600176.SH', 'akshare_daily',"
                  " ?||'T15:00:00+08:00', '10', '11', '9', '10.5', 100000)",
                  (f"2026-10-{i+1:02d}",))
    c.execute("INSERT INTO paper_fill(fill_id, order_id, account_id, symbol,"
              " side, quantity, price, amount, fee, source_ts, created_at)"
              " VALUES ('f1','o1','advisor_portfolio','600176.SH','buy',"
              " 100,'10.5','1050','5','2026-10-20T15:00:00+08:00', ?)", (now,))
    c.execute("INSERT INTO discovery_item(discovery_id, adapter_id,"
              " adapter_version, route_id, source_item_id, title,"
              " raw_payload_hash, first_seen_at, retrieved_at, fact_status)"
              " VALUES ('d1','l2_flash','0.1','ths','x','快讯标题',"
              " 'h',?,?,'unverified')", (now, now))
    c.commit()


def test_symbol_chart_with_marks(tmp_path):
    c = _conn(tmp_path)
    _seed(c)
    ch = lw.symbol_chart(c, "600176.SH")
    assert len(ch["bars"]) == 40
    assert ch["marks"][0]["side"] == "buy"
    assert ch["marks"][0]["ts"] == "2026-10-20T15:00:00+08:00"
    # bar_end_ts 与 mark ts 同格式可对齐（前端按分钟级匹配）
    assert ch["bars"][19]["bar_end_ts"].startswith("2026-10-20")


def test_discovery_list_filters(tmp_path):
    c = _conn(tmp_path)
    _seed(c)
    rows = lw.discovery_list(c)
    assert len(rows) == 1 and rows[0]["adapter_id"] == "l2_flash"
    # 官方文档不进发现面板
    c.execute("INSERT INTO official_document(doc_id, source_id, source_url,"
              " sha256, path, content_type, published_at, title, fetched_at,"
              " dedup_key) VALUES ('doc1','s1','http://x','h','','text/html',"
              " '2026-12-05T09:00:00+08:00','公告',?,'k1')", (ma_db.utcnow(),))
    c.commit()
    assert len(lw.discovery_list(c)) == 1


def test_symbol_chart_validation(tmp_path):
    c = _conn(tmp_path)
    import pytest
    with pytest.raises(ValueError):
        lw.symbol_chart(c, " ")
    empty = lw.symbol_chart(c, "999999.SH")   # 无数据：空 bars 不炸
    assert empty["bars"] == [] and empty["marks"] == []
