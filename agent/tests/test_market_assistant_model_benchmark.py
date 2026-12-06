"""AGT-013：角色绑定前基准测试——schema 通过率/字段错误/延迟/verdict 门。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant.model_benchmark import (
    BENCHMARK_DATASET, binding_verdict, run_benchmark)


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _good_fn(text: str):
    return {"event_type": "company_event",
            "direction": -1 if ("更正" in text or "问询" in text
                                or "减持" in text or "停产" in text
                                or "不属实" in text)
                        else (1 if ("回购" in text or "协议" in text) else 0)}


def _bad_fn(text: str):
    return {"event_type": "whatever", "direction": "up"}   # schema 全崩


def test_dry_run_pending(tmp_path):
    """无 call_fn：结构干跑，verdict=pending（不冒充通过）。"""
    c = _conn(tmp_path)
    r = run_benchmark(c, "cheap_worker", "Xing4.1-Preview")
    assert r.verdict == "pending" and r.n_samples == len(BENCHMARK_DATASET)
    assert binding_verdict(c, "cheap_worker", "Xing4.1-Preview") == "pending"


def test_good_model_approved(tmp_path):
    c = _conn(tmp_path)
    r = run_benchmark(c, "trader_fast", "deepseek-chat", call_fn=_good_fn)
    assert r.verdict == "approved" and r.schema_pass_pct == 100.0
    assert r.field_error_rate == 0.0
    assert r.p50_latency_s is not None and r.p95_latency_s is not None
    assert binding_verdict(c, "trader_fast", "deepseek-chat") == "approved"


def test_bad_model_rejected(tmp_path):
    c = _conn(tmp_path)
    r = run_benchmark(c, "cheap_worker", "fake-model", call_fn=_bad_fn)
    assert r.verdict == "rejected" and r.schema_pass_pct == 0.0
    assert binding_verdict(c, "cheap_worker", "fake-model") == "rejected"


def test_benchmark_rows_persisted(tmp_path):
    c = _conn(tmp_path)
    run_benchmark(c, "cheap_worker", "m1")
    run_benchmark(c, "cheap_worker", "m1")
    n = c.execute("SELECT COUNT(*) FROM model_benchmark WHERE model_name='m1'"
                  ).fetchone()[0]
    assert n == 2
    roles = {r[0] for r in c.execute("SELECT role FROM model_benchmark")}
    assert "cheap_worker" in roles
