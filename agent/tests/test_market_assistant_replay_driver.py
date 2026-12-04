"""P6 收尾验收：回放驱动（RPL-014）、虚拟延迟模型（TIME-005）、日历金丝雀（RPL-010）、LLM 污染声明（RPL-011）。"""
from decimal import Decimal
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.clock import DualClock
from src.market_assistant.replay_gateway import ReplayGateway
from src.market_assistant.replay_driver import (
    AnalysisDelayModel, ReplayBlocked, run_session,
)
from src.market_assistant.broker.engine import Bar, BrokerEngine, Lot, PaperAccount
from src.market_assistant.pipeline import ForwardLoop
from src.market_assistant.config import AssistantConfig


def mkconn(tmp_path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    for d, o in [("2026-12-03",1),("2026-12-04",1),("2026-12-05",0),("2026-12-06",0),("2026-12-07",1)]:
        ma_db.insert_calendar_day(conn, d, "cn_a", bool(o), "manual_fixture")
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256, path, content_type, published_at, title, fetched_at, dedup_key, visible_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("doc-1","s","http://x/1","ab","p","text/html","2026-12-04","早间公告", ma_db.utcnow(),"k1","2026-12-04T08:30:00+08:00"))
    conn.commit()
    return conn


def bar(ts="2026-12-04T09:31:00+08:00"):
    return Bar(symbol="600176.SH", source_ts=ts, open=Decimal("10"), high=Decimal("10.2"),
               low=Decimal("9.9"), close=Decimal("10.1"), volume=1_000_000)


# ---- TIME-005：版本化固定延迟模型 ----
def test_time005_delay_model(tmp_path):
    clock = DualClock("2026-12-04T09:00:00+08:00", wall_now=lambda: "w")
    m1 = AnalysisDelayModel(version="v1", delay_seconds=30)
    dt = m1.decision_ts("2026-12-04T09:30:00+08:00", clock)
    assert dt.endswith("09:30:30+08:00")
    # 同版本确定：重算一致
    assert AnalysisDelayModel("v1", 30).decision_ts("2026-12-04T09:30:00+08:00", clock) == dt
    # 换版本 → 不同延迟语义（版本必须随实验快照固定）
    assert AnalysisDelayModel("v2", 60).version == "v2"
    assert AnalysisDelayModel("v2", 60).delay_seconds == 60


# ---- 回放驱动：正常闭环 ----
def test_run_session_e2e(tmp_path):
    conn = mkconn(tmp_path)
    clock = DualClock("2026-12-04T09:00:00+08:00", wall_now=lambda: "2026-12-04T01:00:00+00:00")
    gw = ReplayGateway(conn, "run-1", "2026-12-04", clock=clock)
    acct = PaperAccount("acct-1", Decimal("100000"))
    eng = BrokerEngine(acct)
    loop = ForwardLoop(conn, eng, AssistantConfig())
    out = run_session(conn, gw, clock, eng, loop, "2026-12-04",
                      bars=[bar()], prices={"600176.SH": Decimal("10.1")},
                      next_session="2026-12-07")
    assert out["docs_seen"] == 1 and out["delay_version"] == "v1"
    assert clock.virtual_now().startswith("2026-12-07T09:00")   # 推进到下一开市日
    assert acct.cash == Decimal("100000")                       # 无订单则无变动


# ---- RPL-014：收盘对账金丝雀——篡改账本 → 阻断 + 审计 ----
def test_rpl014_eod_reconcile_canary(tmp_path):
    conn = mkconn(tmp_path)
    clock = DualClock("2026-12-04T09:00:00+08:00", wall_now=lambda: "w")
    gw = ReplayGateway(conn, "run-1", "2026-12-04", clock=clock)
    acct = PaperAccount("acct-1", Decimal("100000"))
    from src.market_assistant.broker.engine import LedgerEntry
    acct.ledger.append(LedgerEntry("fake", Decimal("1"), Decimal("100001")))  # 污染
    eng = BrokerEngine(acct)
    loop = ForwardLoop(conn, eng, AssistantConfig())
    with pytest.raises(ReplayBlocked):
        run_session(conn, gw, clock, eng, loop, "2026-12-04",
                    bars=[bar()], prices={"600176.SH": Decimal("10.1")})
    row = conn.execute("SELECT * FROM audit_log WHERE action='replay_eod_blocked'").fetchone()
    assert row is not None and "2026-12-04" in row["detail_json"]
    # 虚拟时钟不得越过收盘继续推进（阻断在 advance_session 之前）
    assert clock.virtual_now().startswith("2026-12-04T15:00")


# ---- RPL-010：非交易日日历金丝雀 ----
def test_rpl010_calendar_canary(tmp_path):
    conn = mkconn(tmp_path)
    clock = DualClock("2026-12-04T09:00:00+08:00", wall_now=lambda: "w")
    from src.market_assistant.timegate import TimeGate
    g = TimeGate(conn)
    # 周五的下一开市日是周一，不是 date+1 的周六
    assert g.next_session("2026-12-04") == "2026-12-07"
    assert g.is_session_open("2026-12-05") is False
    # 周六 as_of：周五的历史文档仍可见；周一的未来文档（诱饵）必须被剔除
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256, path, content_type, published_at, title, fetched_at, dedup_key, visible_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("doc-future","s","http://x/f","ef","p2","text/html","2026-12-07","周一公告", ma_db.utcnow(),"k2","2026-12-07T08:30:00+08:00"))
    conn.commit()
    gw_sat = ReplayGateway(conn, "run-x", "2026-12-05", clock=clock)
    ids = [d["doc_id"] for d in gw_sat.documents()]
    assert "doc-1" in ids and "doc-future" not in ids


# ---- RPL-011：LLM 决策污染声明（快照标注） ----
def test_rpl011_llm_decision_labelled(tmp_path):
    conn = mkconn(tmp_path)
    from src.market_assistant.llm import analyzer as ma_analyzer
    az = ma_analyzer.Analyzer(conn, call_llm=lambda e, p, m: ({"event_type": "policy", "importance": "high", "title": "t"}, 0),
                              model_mode="llm_decision")
    az.analyze("classify", "p", ma_analyzer.EVENT_SCHEMA)
    snap = conn.execute("SELECT model_mode FROM model_context_snapshot").fetchone()
    assert snap["model_mode"] == "llm_decision"   # 训练污染风险模式显著标注
    az2 = ma_analyzer.Analyzer(conn, call_llm=lambda e, p, m: ({"event_type": "policy", "importance": "high", "title": "t"}, 0))
    az2.analyze("classify", "p", ma_analyzer.EVENT_SCHEMA)
    modes = [r["model_mode"] for r in conn.execute("SELECT model_mode FROM model_context_snapshot").fetchall()]
    assert modes.count("structured_extraction_only") == 1


# ---- RPL-006：PIT universe 全面金丝雀（上市/退市/ST/成分/简称的时点还原） ----
def test_rpl006_pit_universe_canary(tmp_path):
    conn = mkconn(tmp_path)
    clock = DualClock("2026-09-01T09:00:00+08:00", wall_now=lambda: "w")
    gw = ReplayGateway(conn, "run-pit", "2026-10-15", clock=clock)
    # 历史：6月上市；9月被 ST；10月（实验 as_of 之后）改名且 11 月退市——都是未来
    conn.execute("INSERT INTO universe_snapshot(as_of, symbol, security_type, listed, st_flag, display_name) VALUES (?,?,?,?,?,?)",
                 ("2026-06-01", "600176.SH", "stock", 1, 0, "中国巨石"))
    conn.execute("INSERT INTO universe_snapshot(as_of, symbol, security_type, listed, st_flag, display_name) VALUES (?,?,?,?,?,?)",
                 ("2026-09-01", "600176.SH", "stock", 1, 1, "中国巨石"))
    conn.execute("INSERT INTO universe_snapshot(as_of, symbol, security_type, listed, st_flag, display_name) VALUES (?,?,?,?,?,?)",
                 ("2026-11-01", "600176.SH", "stock", 1, 0, "巨石科技"))   # 未来改名摘帽
    conn.execute("INSERT INTO universe_snapshot(as_of, symbol, security_type, listed, st_flag, display_name) VALUES (?,?,?,?,?,?)",
                 ("2026-12-01", "600176.SH", "stock", 0, 0, "巨石科技"))   # 未来退市
    conn.commit()
    # 时点还原：实验 as_of（10-15）应看到 9-01 版本（ST 中），不是 6 月也不是 11 月
    m = gw.universe_membership("600176.SH")
    assert m["st_flag"] == 1 and m["display_name"] == "中国巨石"
    # 更早 as_of 查询（PIT 时间旅行）：6 月时点看到未 ST、旧简称
    m6 = gw.universe_membership("600176.SH", as_of="2026-06-15")
    assert m6["st_flag"] == 0 and m6["display_name"] == "中国巨石"
    # 历史全快照：未来行（11-01、12-01）被剔除 + leak 留痕
    hist = gw.universe_history("600176.SH")
    assert [h["as_of"] for h in hist] == ["2026-06-01", "2026-09-01"]
    leaks = conn.execute(
        "SELECT * FROM replay_leak_audit WHERE canary_id='RPL-006-universe'").fetchall()
    assert len(leaks) == 2 and all("2026-1" in l["detail"] for l in leaks)
    # 退市时点在实验 as_of 之后：不得提前知道
    assert all(h["listed"] == 1 for h in hist)


def test_rpl006_benchmark_membership_pit(tmp_path):
    conn = mkconn(tmp_path)
    clock = DualClock("2026-06-01T09:00:00+08:00", wall_now=lambda: "w")
    gw = ReplayGateway(conn, "run-bm", "2026-06-15", clock=clock)
    conn.execute("INSERT INTO universe_snapshot(as_of, symbol, security_type, listed, st_flag, benchmark_member) VALUES (?,?,?,?,?,?)",
                 ("2026-01-01", "000823.SZ", "stock", 1, 0, "csi300"))
    conn.execute("INSERT INTO universe_snapshot(as_of, symbol, security_type, listed, st_flag, benchmark_member) VALUES (?,?,?,?,?,?)",
                 ("2026-06-01", "000823.SZ", "stock", 1, 0, None))   # 6 月被调出成分
    conn.execute("INSERT INTO universe_snapshot(as_of, symbol, security_type, listed, st_flag, benchmark_member) VALUES (?,?,?,?,?,?)",
                 ("2026-07-01", "000823.SZ", "stock", 1, 0, "csi300"))  # 未来调回
    conn.commit()
    assert gw.universe_membership("000823.SZ")["benchmark_member"] is None      # 6-15 时点已调出
    assert gw.universe_membership("000823.SZ", as_of="2026-03-01")["benchmark_member"] == "csi300"
    hist = gw.universe_history("000823.SZ")
    assert [h["as_of"] for h in hist] == ["2026-01-01", "2026-06-01"]           # 7 月行被剔除
