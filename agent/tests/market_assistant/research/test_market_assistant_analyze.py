"""LLM 分析接入回放：文档→事件→信号→订单→成交（fixture LLM，无网络）。"""
from decimal import Decimal
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.clock import DualClock
from src.market_assistant.replay_gateway import ReplayGateway
from src.market_assistant.replay_driver import AnalysisDelayModel, run_session
from src.market_assistant.replay_analysis import analyze_document, build_prompt, EVENT_DIRECTION_SCHEMA
from src.market_assistant.llm.analyzer import Analyzer
from src.market_assistant.broker.engine import Bar, BrokerEngine, PaperAccount
from src.market_assistant.pipeline import ForwardLoop
from src.market_assistant.config import AssistantConfig


@pytest.fixture
def env(tmp_path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    for d, o in [("2026-12-03",1),("2026-12-04",1),("2026-12-05",0),("2026-12-07",1)]:
        ma_db.insert_calendar_day(conn, d, "cn_a", bool(o), "fixture")
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake content")
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256, path, content_type, published_at, title, fetched_at, dedup_key, visible_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("doc-1","cninfo_sse","http://x/1","ab",str(pdf),"application/pdf","2026-12-03","子公司停产公告", ma_db.utcnow(),"k1","2026-12-04T09:00:00+08:00"))
    conn.commit()
    clock = DualClock("2026-12-04T09:00:00+08:00", wall_now=lambda: "w")
    gw = ReplayGateway(conn, "run-1", "2026-12-04", clock=clock)
    acct = PaperAccount("acct-1", Decimal("100000"))
    eng = BrokerEngine(acct)
    loop = ForwardLoop(conn, eng, AssistantConfig())
    return conn, clock, gw, acct, eng, loop


def fake_llm(direction=1, symbol="600176.SH"):
    def call(env, prompt, max_tokens):
        return ({"event_type": "company_event", "importance": "high",
                 "direction": direction, "confidence": 0.7,
                 "symbol": symbol, "summary": "供给收缩",
                 "reasoning": "证据：供给收缩表述明确"}, Decimal("0.01"))
    return call


def test_analyze_document_creates_traceable_signal(env):
    conn, clock, gw, acct, eng, loop = env
    doc = gw.documents()[0]
    az = Analyzer(conn, call_llm=fake_llm())
    sid = analyze_document(conn, doc, az, AssistantConfig())
    assert sid is not None
    trace = __import__("src.market_assistant.signals", fromlist=["trace_signal"]).trace_signal(conn, sid)
    assert trace["document"]["doc_id"] == "doc-1" and trace["document"]["sha256"] == "ab"
    assert trace["signal"]["direction"] == 1
    assert "未校准" in trace["signal"]["reasoning"]
    # LLM 调用留痕（input_hash + 不可变快照）
    assert conn.execute("SELECT COUNT(*) FROM llm_analysis_run").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM model_context_snapshot").fetchone()[0] == 1
    # 同一文档重复分析不重复（防重复调 LLM）
    assert analyze_document(conn, doc, az, AssistantConfig()) is None


def test_neutral_direction_no_signal(env):
    conn, clock, gw, acct, eng, loop = env
    doc = gw.documents()[0]
    az = Analyzer(conn, call_llm=fake_llm(direction=0))
    assert analyze_document(conn, doc, az, AssistantConfig()) is None
    assert conn.execute("SELECT COUNT(*) FROM signal").fetchone()[0] == 0


def test_run_session_with_analyzer_full_chain(env):
    conn, clock, gw, acct, eng, loop = env
    az = Analyzer(conn, call_llm=fake_llm())
    bar = Bar(symbol="600176.SH", source_ts="2026-12-04T15:00:00+08:00",
              open=Decimal("10.00"), high=Decimal("10.20"), low=Decimal("9.90"),
              close=Decimal("10.10"), volume=1_000_000)
    out = run_session(conn, gw, clock, eng, loop, "2026-12-04", [bar],
                      prices={"600176.SH": Decimal("10.10")},
                      delay=AnalysisDelayModel("v1", 30),
                      analyzer=az)
    assert out["signals"] == 1 and out["orders"] == 1
    # 成交发生：现金减少（限价 10.00 成交 500 股 + 费 5）
    assert acct.cash < Decimal("100000")
    assert any(o.status == "filled" for o in acct.orders.values())
    # 对照组：无 analyzer → 无信号无订单
    acct2 = PaperAccount("acct-2", Decimal("100000"))
    eng2 = BrokerEngine(acct2)
    loop2 = ForwardLoop(conn, eng2, AssistantConfig())
    clock2 = DualClock("2026-12-04T09:00:00+08:00", wall_now=lambda: "w")
    gw2 = ReplayGateway(conn, "run-2", "2026-12-04", clock=clock2)
    out2 = run_session(conn, gw2, clock2, eng2, loop2, "2026-12-04", [bar],
                       prices={"600176.SH": Decimal("10.10")},
                       delay=AnalysisDelayModel("v1", 30), analyzer=None)
    assert out2["signals"] == 0 and out2["orders"] == 0


def test_prompt_marks_degraded():
    p = build_prompt("标题", "", degraded=True)
    assert "degraded" in p
