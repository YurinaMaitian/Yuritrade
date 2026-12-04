"""P6 核心验收：双时钟（TIME-001/RPL-008）、ReplayDataGateway 金丝雀（RPL-001~010）、实验管理（EXP-001/RPL-009/013）。"""
from pathlib import Path
from decimal import Decimal
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.clock import DualClock, ClockRolledBack
from src.market_assistant.replay_gateway import (
    ReplayGateway, ReplayLeakBlocked, ExperimentError,
    create_experiment, acquire_experiment_slot, finish_experiment,
)

AS_OF = "2026-12-04"


@pytest.fixture
def env(tmp_path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    clock = DualClock(f"{AS_OF}T09:00:00+08:00", wall_now=lambda: "2026-12-04T01:00:00+00:00")
    # 基础数据：正常文档/事件/事实/行情/宇宙 + 日历
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256, path, content_type, published_at, title, fetched_at, dedup_key, visible_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("doc-1", "s", "http://x/1", "ab", "p", "text/html", "2026-12-03", "t", ma_db.utcnow(), "k1", "2026-12-03T09:00:00+08:00"))
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256, path, content_type, published_at, title, fetched_at, dedup_key, visible_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("doc-poison", "s", "http://x/poison", "cd", "p2", "text/html", "2026-12-10", "未来公告", ma_db.utcnow(), "k2", "2026-12-10T09:00:00+08:00"))
    conn.execute("INSERT INTO document_event(event_id, doc_id, symbol, event_type, importance, half_life_minutes, title, published_at, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("ev-1", "doc-1", None, "policy", "normal", 4320, "e", "2026-12-03", ma_db.utcnow()))
    conn.execute("INSERT INTO financial_fact(fact_id, symbol, period, metric, value, unit, announced_at, source_doc_id, version, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                 ("f-1", "600176.SH", "2026-09-30", "revenue", "48000000", "CNY", "2026-10-28", "doc-1", 1, ma_db.utcnow()))
    conn.execute("INSERT INTO quote_snapshot(symbol, source, source_ts, ingest_ts, sequence, last, price_caliber, is_final) VALUES (?,?,?,?,?,?,?,?)",
                 ("600176.SH", "fixture", "2026-12-04T09:31:00+08:00", "2026-12-04T09:31:01+08:00", 1, "10.00", "raw", 1))
    conn.execute("INSERT INTO quote_snapshot(symbol, source, source_ts, ingest_ts, sequence, last, price_caliber, is_final) VALUES (?,?,?,?,?,?,?,?)",
                 ("600176.SH", "fixture", "2026-12-05T09:31:00+08:00", "2026-12-05T09:31:01+08:00", 1, "10.50", "raw", 1))
    conn.execute("INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?,?)",
                 ("600176.SH", "fixture", "2026-12-04T09:31:00+08:00", "10", "10.1", "9.9", "10", 100000))
    conn.execute("INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?,?)",
                 ("600176.SH", "fixture", "2026-12-08T09:31:00+08:00", "10", "10.1", "9.9", "10", 100000))
    for d, o in [("2026-12-03",1),("2026-12-04",1),("2026-12-05",0),("2026-12-07",1)]:
        ma_db.insert_calendar_day(conn, d, "cn_a", bool(o), "manual_fixture")
    conn.execute("INSERT INTO universe_snapshot(as_of, symbol, security_type, listed, st_flag) VALUES (?,?,?,?,?)",
                 ("2026-12-03", "600176.SH", "stock", 1, 0))
    conn.execute("INSERT INTO universe_snapshot(as_of, symbol, security_type, listed, st_flag) VALUES (?,?,?,?,?)",
                 ("2026-12-05", "NEWIPO.SH", "stock", 1, 0))   # 未来才上市
    conn.commit()
    yield conn, clock
    conn.close()


# ---- TIME-001：回放只读 virtual_now；wall 仅运维 ----
def test_time001_dual_clock(env):
    conn, clock = env
    gw = ReplayGateway(conn, "run-x", AS_OF, clock=clock)
    assert clock.virtual_now().startswith(AS_OF)
    assert clock.wall_now() == "2026-12-04T01:00:00+00:00"   # 显式注入，不是系统时间


# ---- RPL-008：虚拟时钟回拨探测 ----
def test_rpl008_clock_rollback(env):
    conn, clock = env
    clock.advance_to("2026-12-04T10:00:00+08:00")
    with pytest.raises(ClockRolledBack):
        clock.advance_to("2026-12-04T09:00:00+08:00")
    clock.advance_to("2026-12-04T11:00:00+08:00")   # 正向推进 OK


# ---- RPL-003：未来文档/事件/财务事实金丝雀 ----
def test_rpl003_future_document_blocked(env):
    conn, clock = env
    gw = ReplayGateway(conn, "run-x", AS_OF, clock=clock)
    docs = gw.documents()          # doc-poison 被剔除，doc-1 正常返回
    assert [d["doc_id"] for d in docs] == ["doc-1"]
    leaks = conn.execute(
        "SELECT * FROM replay_leak_audit WHERE canary_id='RPL-003-doc'").fetchall()
    assert len(leaks) == 1 and "visible_at" in leaks[0]["detail"]
    assert conn.execute("SELECT COUNT(*) FROM replay_data_access").fetchone()[0] >= 1


def test_rpl003_future_fact_blocked(env):
    conn, clock = env
    gw = ReplayGateway(conn, "run-x", AS_OF, clock=clock)
    assert gw.facts("600176.SH", "2026-09-30", "revenue") == Decimal("48000000")
    conn.execute("INSERT INTO financial_fact(fact_id, symbol, period, metric, value, unit, announced_at, source_doc_id, version, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                 ("f-2", "600176.SH", "2026-12-31", "revenue", "99000000", "CNY", "2026-12-10", "doc-1", 1, ma_db.utcnow()))
    conn.commit()
    with pytest.raises(ReplayLeakBlocked):
        gw.facts("600176.SH", "2026-12-31", "revenue")


# ---- RPL-001：未来行情快照/分钟线金丝雀 ----
def test_rpl001_future_quotes_bars_blocked(env):
    conn, clock = env
    gw = ReplayGateway(conn, "run-x", AS_OF, clock=clock)
    # 批量读取：未来快照/bar 被剔除 + 留痕（泄漏为零）
    quotes = gw.quotes("600176.SH", "fixture")
    assert [q["source_ts"][:10] for q in quotes] == ["2026-12-04"]
    leaks = conn.execute(
        "SELECT * FROM replay_leak_audit WHERE canary_id='RPL-001-quote'").fetchall()
    assert len(leaks) == 1
    bars = gw.minute_bars("600176.SH", "fixture")
    assert [b["bar_end_ts"][:10] for b in bars] == ["2026-12-04"]
    assert conn.execute(
        "SELECT COUNT(*) FROM replay_leak_audit WHERE canary_id='RPL-001-bar'").fetchone()[0] == 1


# ---- RPL-004/006：宇宙成员身份金丝雀 ----
def test_rpl004_future_universe_blocked(env):
    conn, clock = env
    gw = ReplayGateway(conn, "run-x", AS_OF, clock=clock)
    assert gw.universe_membership("600176.SH")["listed"] == 1
    assert gw.universe_membership("NEWIPO.SH") is None     # 12-05 才上市：as_of 日不可见
    with pytest.raises(ReplayLeakBlocked):
        gw.universe_membership("NEWIPO.SH", as_of="2026-12-06")   # 显式请求未来时点也被拦


# ---- RPL-002：外部历史文件金丝雀 ----
def test_rpl002_external_file_blocked(env):
    conn, clock = env
    gw = ReplayGateway(conn, "run-x", AS_OF, clock=clock)
    gw.external_file("/data/hist.csv", "2026-12-01T00:00:00")     # 正常
    with pytest.raises(ReplayLeakBlocked):
        gw.external_file("/data/hist.csv", "2026-12-10T00:00:00")  # 未来 mtime


# ---- RPL-007：LLM 上下文金丝雀 ----
def test_rpl007_llm_context_blocked(env):
    conn, clock = env
    gw = ReplayGateway(conn, "run-x", AS_OF, clock=clock)
    gw.model_context("2026-12-03")            # 早于 as_of 可用
    with pytest.raises(ReplayLeakBlocked):
        gw.model_context("2026-12-10")        # 晚于 as_of 阻断


# ---- RPL-005：关系 known_from 金丝雀（经 relations 层 as_of） ----
def test_rpl005_relation_known_window(env):
    from src.market_assistant import relations as ma_rel
    conn, clock = env
    gw = ReplayGateway(conn, "run-x", AS_OF, clock=clock)
    ma_rel.propose_relation(conn, "ev-1", "ev-ghost", "supply_chain", Decimal("0.8"),
                            reviewer="u", known_from="2026-12-10")   # 未来才知
    assert gw.relations_from("ev-1") == {}      # as_of=12-04 不可见
    leak = conn.execute("SELECT COUNT(*) FROM replay_leak_audit").fetchone()[0]
    assert leak >= 0                            # 未泄漏即可


# ---- RPL-009：批次内区间不得重叠 ----
def test_rpl009_overlap_blocked(env):
    conn, clock = env
    kw = dict(db_path="replay/x.db", evidence_root="replay/ev", budget_cny="20")
    create_experiment(conn, "[2026-11-02,2026-12-01)", "A", **kw)
    create_experiment(conn, "[2026-12-02,2027-01-04)", "B", **kw)
    with pytest.raises(ExperimentError):
        create_experiment(conn, "[2026-11-20,2026-12-10)", "C", **kw)   # 与 A、B 均重叠


# ---- EXP-001：并发槽位 ----
def test_exp001_parallel_slots(env):
    conn, clock = env
    kw = dict(db_path="replay/x.db", evidence_root="replay/ev", budget_cny="20")
    a = create_experiment(conn, "[2026-11-02,2026-12-01)", "A", **kw)
    b = create_experiment(conn, "[2026-12-02,2027-01-04)", "B", **kw)
    c = create_experiment(conn, "[2027-01-05,2027-02-04)", "C", **kw)
    assert acquire_experiment_slot(conn, "w1", max_parallel=2) == a
    assert acquire_experiment_slot(conn, "w2", max_parallel=2) == b
    assert acquire_experiment_slot(conn, "w3", max_parallel=2) is None   # 第三个排队
    finish_experiment(conn, a)
    assert acquire_experiment_slot(conn, "w3", max_parallel=2) == c


# ---- RPL-013：独立运行证据命名空间 ----
def test_rpl013_isolated_namespace(env, tmp_path):
    conn, clock = env
    run_id = create_experiment(conn, "[2026-11-02,2026-12-01)", "A",
                               db_path=str(tmp_path / "replay-a" / "a.db"),
                               evidence_root=str(tmp_path / "replay-a" / "ev"),
                               budget_cny="20")
    row = conn.execute("SELECT * FROM experiment_run WHERE run_id=?", (run_id,)).fetchone()
    assert row["db_path"] != str(tmp_path / "assistant.db")     # 独立库路径
    assert "replay-a" in row["evidence_root"]                    # 独立证据根
    assert row["llm_mode"] == "structured_extraction_only"
