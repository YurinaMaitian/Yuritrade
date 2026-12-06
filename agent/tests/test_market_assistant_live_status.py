"""v23 实时工作台扩展：情报视图 + LLM 用量统计的 SQL 语义。"""

from __future__ import annotations

import json
from pathlib import Path

import src.market_assistant.db as ma_db


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def test_intel_flash_query_l2_only(tmp_path):
    """情报视图只取 L2 快媒体，排除热榜(L3)与社交线索。"""
    c = _conn(tmp_path)
    now = ma_db.utcnow()
    for i, (adapter, flags) in enumerate([
            ("l2_flash", {"tier": "L2"}),
            ("dailyhot", {}),
            ("social", {})]):
        c.execute("INSERT INTO discovery_item(discovery_id, adapter_id,"
                  " adapter_version, route_id, source_item_id, title,"
                  " raw_payload_hash, first_seen_at, retrieved_at,"
                  " fact_status, coverage_flags) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (f"d{i}", adapter, "0.1", "r", f"id{i}", f"标题{i}",
                   f"h{i}", now, now, "unverified", json.dumps(flags)))
    c.commit()
    rows = c.execute(
        "SELECT title, coverage_flags FROM discovery_item"
        " WHERE coverage_flags LIKE '%L2%' ORDER BY retrieved_at DESC LIMIT 10"
    ).fetchall()
    assert len(rows) == 1 and rows[0]["title"] == "标题0"


def test_llm_usage_by_purpose(tmp_path):
    """用量按用途聚合：调用数+成本，空结果零崩溃。"""
    c = _conn(tmp_path)
    today = ma_db.utcnow()[:10]
    for purpose, cost in [("analyze", "0.5"), ("trader_review", "0.2"),
                          ("analyze", "0.3")]:
        c.execute("INSERT INTO llm_analysis_run(run_id, model_env, purpose,"
                  " input_hash, output_json, cost_cny, ok, created_at)"
                  " VALUES (?,?,?,?,?,?,?,?)",
                  (f"r-{purpose}-{cost}", "cheap", purpose, "h", "{}",
                   cost, 1, ma_db.utcnow()))
    c.commit()
    rows = c.execute(
        "SELECT purpose, COUNT(*) AS n, COALESCE(SUM(CAST(cost_cny AS REAL)),0) AS cost"
        " FROM llm_analysis_run WHERE substr(created_at,1,10)=?"
        " GROUP BY purpose", (today,)).fetchall()
    agg = {r["purpose"]: {"calls": r["n"], "cost": r["cost"]} for r in rows}
    assert agg["analyze"] == {"calls": 2, "cost": 0.8}
    assert agg["trader_review"] == {"calls": 1, "cost": 0.2}
    # 空库：今日零调用 → 全零，不炸
    c2 = _conn(tmp_path / "sub")
    empty = c2.execute(
        "SELECT purpose, COUNT(*) AS n FROM llm_analysis_run"
        " WHERE substr(created_at,1,10)=? GROUP BY purpose", (today,)).fetchall()
    assert empty == []
