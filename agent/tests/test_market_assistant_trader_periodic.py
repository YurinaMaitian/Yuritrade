"""Trader 定期审议（PERIODIC_REVIEW）验收：去重/预算熔断/VETO 撤单/护栏。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _mk(conn, run_id="run-1", budget="20"):
    conn.execute("INSERT INTO experiment_run(run_id, mode, label, replay_interval,"
                 " clock_mode, db_path, evidence_root, budget_cny, llm_mode, status,"
                 " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (run_id, "synthetic_stress", "t", "[2026-11-24,2026-12-04)",
                  "virtual", "/tmp/x.db", "/tmp/ev", budget, "structured", "running",
                  ma_db.utcnow()))
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256,"
                 " path, content_type, published_at, title, fetched_at, dedup_key)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?)",
                 ("d1", "s1", "http://x/1", "h1", "", "text/html",
                  "2026-12-04T09:00:00+08:00", "公告", ma_db.utcnow(), "k1"))
    conn.execute("INSERT INTO document_event(event_id, doc_id, symbol, event_type,"
                 " importance, half_life_minutes, title, published_at, created_at)"
                 " VALUES (?,?,?,?,?,?,?,?,?)",
                 ("ev-1", "d1", "600176.SH", "company_event", "high", 240,
                  "公告", "2026-12-04T09:00:00+08:00", ma_db.utcnow()))
    conn.execute("INSERT INTO signal(signal_id, event_id, doc_id, run_id, symbol, direction,"
                 " confidence, reasoning, model_env, status, created_at)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("sig-1", "ev-1", "d1", run_id, "600176.SH", 1, 0.8, "t", "fixture",
                  "active", ma_db.utcnow()))
    conn.commit()


def _review(conn, trader_fn, ts="2026-12-04T10:00:00+08:00"):
    from src.market_assistant.scripts.replay_minute import _trader_periodic_review
    return _trader_periodic_review(conn, None, ["600176.SH"], ts, 5,
                                   trader_fn, "run-1")


def test_wiring_two_arg_signature(tmp_path):
    """trader_fn 以 (ctx, rendered) 双参数被调用（之前的单参数坑）。"""
    c = _conn(tmp_path)
    _mk(c)
    calls = []
    def fake(ctx, rendered):
        calls.append((ctx, rendered))
        return "APPROVE"
    _review(c, fake)
    assert len(calls) == 1
    ctx, rendered = calls[0]
    assert ctx["wake_reason"] == "PERIODIC_REVIEW"
    assert "600176.SH" in rendered and "VETO" in rendered


def test_veto_cancels_active_plans(tmp_path):
    """LLM 否决 -> 活动信号标 agent_rejected + 审计留痕。"""
    c = _conn(tmp_path)
    _mk(c)
    n = _review(c, lambda ctx, r: "VETO 理由：传闻未证实")
    assert n == 1
    assert c.execute("SELECT status FROM signal WHERE signal_id='sig-1'").fetchone()[0] == "agent_rejected"
    assert c.execute("SELECT COUNT(*) FROM audit_log WHERE action='trader_periodic_veto'").fetchone()[0] == 1


def test_no_change_state_no_duplicate_llm(tmp_path):
    """同一时刻重复审议：第二次 wake_key 去重，LLM 零调用。"""
    c = _conn(tmp_path)
    _mk(c)
    n1 = _review(c, lambda ctx, r: "APPROVE")
    n2 = _review(c, lambda ctx, r: (_ for _ in ()).throw(RuntimeError("不应再调")))
    assert n1 == 1 and n2 == 0


def test_budget_exceeded_skips_with_audit(tmp_path):
    """预算用满 -> 跳过审议 + llm_budget_exceeded 审计。"""
    c = _conn(tmp_path)
    _mk(c, budget="0")
    conn2 = c
    conn2.execute("INSERT INTO llm_analysis_run(run_id, model_env, purpose,"
                  " input_hash, output_json, cost_cny, ok, created_at)"
                  " VALUES (?,?,?,?,?,?,?,?)",
                  ("run-1", "cheap", "analyze", "h", "{}", "5", 1, ma_db.utcnow()))
    conn2.commit()
    n = _review(c, lambda ctx, r: "APPROVE")
    assert n == 0
    assert c.execute("SELECT COUNT(*) FROM audit_log WHERE action='llm_budget_exceeded'").fetchone()[0] == 1


def test_llm_failure_does_not_raise(tmp_path):
    """LLM 抛异常被护栏兜住，runner 语义不受损，留审计。"""
    c = _conn(tmp_path)
    _mk(c)
    def bad(ctx, r):
        raise RuntimeError("simulated hang")
    n = _review(c, bad)     # 不得抛出
    assert n == 0
    assert c.execute("SELECT COUNT(*) FROM audit_log WHERE action='trader_periodic_failed'").fetchone()[0] == 1
