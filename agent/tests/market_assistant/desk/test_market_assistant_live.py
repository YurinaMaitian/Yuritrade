"""R2 shadow 采集验收：真实轮询循环（fixture fetcher），新文档→快推→分析→断点。"""
import json
from decimal import Decimal
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.live_collector import LiveCollector
from src.market_assistant.config import AssistantConfig
from src.market_assistant.sources.collector import Collector

ORG = json.dumps({"stockList": [{"code": "600176", "orgId": "gssh0600176"}]}).encode()
ANN = json.dumps({"announcements": [
    {"announcementId": "A1", "announcementTitle": "实时测试公告一",
     "announcementTime": 1780534800000, "adjunctUrl": "finalpage/2026-06-04/1.PDF"},
    {"announcementId": "A2", "announcementTitle": "实时测试公告二",
     "announcementTime": 1780621200000, "adjunctUrl": "finalpage/2026-06-05/2.PDF"},
]}).encode()
PDF = b"%PDF-1.4 live"


def make_fetcher(calls):
    def fetch(url, form):
        calls.append(url)
        if url.endswith("szse_stock.json"):
            return ORG
        if "hisAnnouncement" in url:
            return ANN
        return PDF + url.encode()   # 每个 URL 内容不同，避免 DOC-003 冲突
    return fetch


@pytest.fixture
def env(tmp_path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    for d, o in [("2026-06-03",1),("2026-06-04",1),("2026-06-05",1),("2026-06-06",0),("2026-06-08",1)]:
        ma_db.insert_calendar_day(conn, d, "cn_a", bool(o), "fixture")
    conn.commit()
    lc = LiveCollector(conn, AssistantConfig(), Collector(conn, evidence_root=tmp_path / "ev"),
                       analyzer=None)
    lc._fetcher = None
    return conn, lc


def test_live_tick_ingests_pushes_and_dedups(env):
    conn, lc = env
    lc._fetcher = make_fetcher([])
    n1 = lc.tick("600176", "sse", "2026-06-01")
    assert n1 == 2                                  # 两篇新公告
    assert conn.execute("SELECT COUNT(*) FROM official_document").fetchone()[0] == 2
    notifs = conn.execute("SELECT COUNT(*) FROM notification WHERE channel='web'").fetchone()[0]
    assert notifs == 2                              # 快推先于解读
    n2 = lc.tick("600176", "sse", "2026-06-01")
    assert n2 == 0                                  # 断点：重复轮询零新增
    hb = conn.execute("SELECT * FROM source_heartbeat WHERE source_id='cninfo_sse'").fetchone()
    assert hb["last_success_at"] is not None


def test_live_tick_with_analysis(env):
    conn, lc = env
    calls = {"n": 0}
    def llm(env_name, prompt, max_tokens):
        calls["n"] += 1
        return ({"event_type": "company_event", "importance": "high", "direction": 1,
                 "confidence": 0.7, "symbol": "600176.SH", "summary": "实时利好",
                 "reasoning": "证据明确"}, Decimal("0"))
    from src.market_assistant.llm.analyzer import Analyzer
    lc.analyzer = Analyzer(conn, call_llm=llm)
    lc._fetcher = make_fetcher([])
    lc.tick("600176", "sse", "2026-06-01")
    assert calls["n"] >= 1                          # LLM 被调用
    assert lc.stats.analyzed >= 1                   # 产生信号
    assert conn.execute("SELECT COUNT(*) FROM signal").fetchone()[0] >= 1


def test_live_poller_error_recorded(env):
    conn, lc = env
    def bad(url, form):
        raise RuntimeError("模拟 403")
    lc._fetcher = bad
    assert lc.tick("600176", "sse", "2026-06-01") == 0
    row = conn.execute("SELECT * FROM audit_log WHERE action='live_poll_failed'").fetchone()
    assert row is not None and lc.stats.errors == 1
