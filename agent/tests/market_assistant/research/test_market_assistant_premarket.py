"""R3 前向：盘前事件队列（周末攒料 → 09:15 分析与信号）。"""
from decimal import Decimal
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.forward import ForwardRunner
from src.market_assistant.broker.engine import Bar, BrokerEngine, PaperAccount
from src.market_assistant.pipeline import ForwardLoop
from src.market_assistant.config import AssistantConfig


@pytest.fixture
def env(tmp_path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    for d, o in [("2026-12-07",1),("2026-12-08",1)]:
        ma_db.insert_calendar_day(conn, d, "cn_a", bool(o), "fixture")
    pdf = tmp_path / "w.pdf"; pdf.write_bytes(b"%PDF-1.4 weekend")
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256, path, content_type, published_at, title, fetched_at, dedup_key, visible_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("doc-w", "cninfo_sse", "http://x/w", "ab", str(pdf), "application/pdf",
                  "2026-12-06", "周末公告", ma_db.utcnow(), "kw", "2026-12-07T09:00:00+08:00"))
    conn.commit()
    acct = PaperAccount("fwd-1", Decimal("100000"))
    eng = BrokerEngine(acct)
    fr = ForwardRunner(conn, AssistantConfig(), eng, ForwardLoop(conn, eng, AssistantConfig()))
    return conn, acct, eng, fr


def test_premarket_processes_weekend_docs(env):
    conn, acct, eng, fr = env
    def fake_llm(env_name, prompt, max_tokens):
        return ({"event_type": "company_event", "importance": "high", "direction": 1,
                 "confidence": 0.7, "symbol": "600176.SH", "summary": "周末利好",
                 "reasoning": "证据明确"}, Decimal("0.01"))
    from src.market_assistant.llm.analyzer import Analyzer
    az = Analyzer(conn, call_llm=fake_llm)
    # 09:00 太早不处理
    assert fr.premarket_analysis("2026-12-07", "2026-12-07T09:00:00+08:00", az) == 0
    # 09:15 有价格缓存后处理（on_signal 需要参考价）
    fr.note_prices({"600176.SH": Bar(symbol="600176.SH", source_ts="2026-12-07T09:15:00+08:00",
                                     open=Decimal("10"), high=Decimal("10"), low=Decimal("10"),
                                     close=Decimal("10"), volume=100)})
    n = fr.premarket_analysis("2026-12-07", "2026-12-07T09:15:00+08:00", az)
    assert n == 1
    assert len(acct.orders) == 1                     # 信号 → 订单
    # 当日不重复处理
    assert fr.premarket_analysis("2026-12-07", "2026-12-07T09:16:00+08:00", az) == 0
    row = conn.execute("SELECT * FROM audit_log WHERE action='forward_premarket'").fetchone()
    assert row is not None
