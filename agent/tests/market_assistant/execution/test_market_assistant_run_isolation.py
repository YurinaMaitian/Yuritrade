"""v5 ISO-001~005：run 级处理隔离 / 管线版本重处理 / runner 生命周期 / agent 路径标记。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import src.market_assistant.db as ma_db
import src.market_assistant.replay_analysis as ra_mod
from src.market_assistant.config import AssistantConfig


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _doc(conn, doc_id="d1", title="关于中标 3.5 亿元项目的公告", sha="h1"):
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256,"
                 " path, content_type, published_at, title, fetched_at, dedup_key)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?)",
                 (doc_id, "s1", f"http://x/{doc_id}", sha, "", "text/html",
                  "2026-12-04T09:00:00+08:00", title, ma_db.utcnow(), f"k-{doc_id}"))
    conn.commit()
    return {"doc_id": doc_id, "title": title, "path": "",
            "published_at": "2026-12-04T09:00:00+08:00"}


class FakeAnalyzer:
    calls = 0

    def __init__(self, direction=1):
        self.direction = direction

    def analyze(self, purpose, prompt, schema):
        type(self).calls += 1
        return SimpleNamespace(ok=True, model_env="fixture", structured={
            "event_type": "company_event", "importance": "high",
            "direction": self.direction, "confidence": 0.7,
            "summary": "测试", "reasoning": "测试",
            "materiality": 0.8, "relevance": 0.8, "novelty": 0.9,
            "materiality_reason": "r", "relevance_reason": "r",
            "novelty_reason": "r"})


def _analyze(conn, doc, run_id, analyzer=None):
    return ra_mod.analyze_document(
        conn, doc, analyzer or FakeAnalyzer(), AssistantConfig(), run_id=run_id)


def test_iso001_two_runs_both_process_same_doc(tmp_path):
    """ISO-001：run A 处理过的文档，run B 必须独立处理（exp5 根因回归）。"""
    c = _conn(tmp_path)
    d = _doc(c)
    FakeAnalyzer.calls = 0
    e1 = _analyze(c, d, "run-A")
    e2 = _analyze(c, d, "run-B")
    assert e1 is not None and e2 is not None
    assert FakeAnalyzer.calls == 2          # 两个 run 各一次 LLM
    n = c.execute("SELECT COUNT(*) FROM document_event WHERE doc_id='d1'").fetchone()[0]
    assert n == 2                            # run-scoped 事件投影
    runs = {r["run_id"] for r in c.execute(
        "SELECT run_id FROM document_event WHERE doc_id='d1'")}
    assert runs == {"run-A", "run-B"}


def test_iso003_same_run_same_pipeline_skips(tmp_path):
    """ISO-003（EV-002 精神保留）：同一 run 同文档同管线版本只处理一次。"""
    c = _conn(tmp_path)
    d = _doc(c)
    FakeAnalyzer.calls = 0
    e1 = _analyze(c, d, "run-A")
    e2 = _analyze(c, d, "run-A")
    assert e1 is not None and e2 is None
    assert FakeAnalyzer.calls == 1


def test_iso002_pipeline_version_change_reprocesses(tmp_path):
    """ISO-002：管线版本变化 → 新处理投影，不得命中旧状态。"""
    c = _conn(tmp_path)
    d = _doc(c)
    FakeAnalyzer.calls = 0
    _analyze(c, d, "run-A")
    old = ra_mod.PIPELINE_VERSION
    try:
        ra_mod.PIPELINE_VERSION = "v5-p1-changed"
        e2 = _analyze(c, d, "run-A")
    finally:
        ra_mod.PIPELINE_VERSION = old
    assert e2 is not None
    assert FakeAnalyzer.calls == 2
    vers = {r["pipeline_version"] for r in c.execute(
        "SELECT pipeline_version FROM document_event WHERE doc_id='d1'")}
    assert vers == {"v5-p0", "v5-p1-changed"}


def test_iso002_content_version_change_reprocesses(tmp_path):
    """文档内容版本（sha256）变化 → 同一 run 重新处理。"""
    c = _conn(tmp_path)
    d = _doc(c)
    _analyze(c, d, "run-A")
    # 同一 doc_id，内容版本变化（更正后重抓）
    c.execute("UPDATE official_document SET sha256='h2' WHERE doc_id='d1'")
    c.commit()
    e2 = _analyze(c, d, "run-A")
    assert e2 is not None


def test_iso004_paused_never_claimed_by_heartbeat(tmp_path):
    """ISO-004：暂停/取消状态不被 runner 心跳覆盖；恢复只能显式认领。"""
    c = _conn(tmp_path)
    c.execute("INSERT INTO experiment_run(run_id, mode, label, replay_interval,"
              " clock_mode, db_path, evidence_root, budget_cny, llm_mode, status,"
              " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              ("run-1", "historical_pit", "t", "[2026-12-01,2026-12-05)",
               "virtual", "/tmp/a.db", "/tmp/e", "20", "structured", "paused",
               ma_db.utcnow()))
    c.commit()
    cur = c.execute("UPDATE experiment_run SET status='running' WHERE run_id=?"
                    " AND status IN ('created','paused')", ("run-1",))
    assert cur.rowcount == 1                  # 显式 resume 允许
    assert c.execute("SELECT status FROM experiment_run WHERE run_id='run-1'").fetchone()[0] == "running"
    # 再次心跳：已是 running，幂等空操作
    cur = c.execute("UPDATE experiment_run SET status='running' WHERE run_id=?"
                    " AND status IN ('created','paused')", ("run-1",))
    assert cur.rowcount == 0
    # 取消后心跳不得复活（v10 守卫语义钉死）
    c.execute("UPDATE experiment_run SET status='cancelled' WHERE run_id='run-1'")
    c.commit()
    cur = c.execute("UPDATE experiment_run SET status='running' WHERE run_id=?"
                    " AND status IN ('created','paused')", ("run-1",))
    assert cur.rowcount == 0
    assert c.execute("SELECT status FROM experiment_run WHERE run_id='run-1'").fetchone()[0] == "cancelled"


def _mk_run(conn, run_id, params, status="done"):
    conn.execute("INSERT INTO experiment_run(run_id, mode, label, replay_interval,"
                 " clock_mode, db_path, evidence_root, budget_cny, llm_mode, status,"
                 " run_params, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (run_id, "historical_pit", "t", "[2026-12-01,2026-12-05)",
                  "virtual", "/tmp/a.db", "/tmp/e", "20", "structured", status,
                  params, ma_db.utcnow()))
    conn.commit()


def test_iso005_unexercised_trader_path_marked(tmp_path):
    """ISO-005：trader=true 但零调用证据 → 标记且幂等；有证据 → 不标记。"""
    from src.market_assistant.agent_path_audit import mark_agent_path_not_exercised
    c = _conn(tmp_path)
    _mk_run(c, "run-old", '{"trader": true}')          # 接线前旧 run
    _mk_run(c, "run-ok", '{"trader": true}')           # 有调用证据
    c.execute("INSERT INTO llm_analysis_run(run_id, model_env, purpose, input_hash,"
              " output_json, cost_cny, ok, created_at) VALUES (?,?,?,?,?,?,?,?)",
              ("run-ok", "cheap", "trader_review", "h", "{}", "0", 1, ma_db.utcnow()))
    _mk_run(c, "run-nocfg", '{"analyze": true}')      # 未开 trader
    c.commit()
    n = mark_agent_path_not_exercised(c)
    assert n == 1
    again = mark_agent_path_not_exercised(c)
    assert again == 0                                  # 幂等
    rows = c.execute("SELECT detail_json FROM audit_log WHERE"
                     " action='agent_path_not_exercised'").fetchall()
    assert len(rows) == 1
    assert "run-old" in rows[0]["detail_json"]
    assert "run-ok" not in rows[0]["detail_json"]      # 有证据不标
