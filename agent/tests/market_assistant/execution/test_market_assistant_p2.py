"""P2 验收测试：官方来源采集、去重、快推、LLM 护栏、信号审计。"""
from decimal import Decimal
from pathlib import Path
import sqlite3
import uuid

import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.sources.collector import Collector, RawDocument, dedup_key
from src.market_assistant.notifications import outbox as ma_outbox

ma_outbox._PUSH_MODE = "all"   # dispatcher 机制测试：绕过推送开关（开关本身有专项测试）
from src.market_assistant.llm import analyzer as ma_analyzer
from src.market_assistant import signals as ma_signals

CNINFO = "cninfo_fixture"


@pytest.fixture
def conn(tmp_path: Path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    yield c
    c.close()


def raw_doc(title="中国巨石：关于子公司停产的公告", published="2026-12-04",
            url="http://static.cninfo.com.cn/finalpage/2026-12-04/test.html",
            content="<html><body>巨石九江基地停产检修</body></html>".encode("utf-8")):
    return RawDocument(source_id=CNINFO, source_url=url, title=title,
                       published_at=published, content=content, content_type="text/html")


# ---- EV-001：证据保存（原始内容 + sha256 + 受控路径） ----
def test_ev001_evidence_saved(conn, tmp_path):
    col = Collector(conn, evidence_root=tmp_path / "evidence")
    res = col.ingest(raw_doc())
    assert res.is_new
    doc = conn.execute("SELECT * FROM official_document WHERE doc_id = ?", (res.doc_id,)).fetchone()
    path = Path(doc["path"])
    assert path.exists() and path.read_bytes().startswith(b"<html>")
    import hashlib
    assert doc["sha256"] == hashlib.sha256(raw_doc().content).hexdigest()
    assert str(tmp_path) in str(path)                     # 落在受控运行目录


# ---- EV-001b：去重（标题规范化 + 发布时间） ----
def test_ev001b_dedup(conn, tmp_path):
    col = Collector(conn, evidence_root=tmp_path / "evidence")
    r1 = col.ingest(raw_doc())
    r2 = col.ingest(raw_doc(title="中国巨石：关于子公司停产的公告 "))  # 多空格
    assert r1.is_new and not r2.is_new and r1.doc_id == r2.doc_id
    assert conn.execute("SELECT COUNT(*) FROM official_document").fetchone()[0] == 1
    r3 = col.ingest(raw_doc(published="2026-12-05"))      # 不同日期 = 新文档
    assert r3.is_new


# ---- EV-002：断点与心跳 ----
def test_ev002_checkpoint_heartbeat(conn, tmp_path):
    col = Collector(conn, evidence_root=tmp_path / "evidence")
    col.set_checkpoint(CNINFO, "list_page", "page=3")
    col2 = Collector(conn, evidence_root=tmp_path / "evidence")
    assert col2.get_checkpoint(CNINFO, "list_page") == "page=3"   # 断点跨实例可读
    col.ingest(raw_doc())
    hb = conn.execute("SELECT * FROM source_heartbeat WHERE source_id = ?", (CNINFO,)).fetchone()
    assert hb["last_success_at"] and hb["last_new_document_at"]


# ---- EV-003：无确切发布日期不得入库 ----
def test_ev003_no_date_refused(conn, tmp_path):
    col = Collector(conn, evidence_root=tmp_path / "evidence")
    with pytest.raises(ValueError):
        col.ingest(raw_doc(published=""))


# ---- POL-001：快推原文先于 LLM 分析 ----
def test_pol001_raw_before_llm(conn):
    n1 = ma_analyzer.fast_push_raw(conn, "中国巨石：停产公告", "http://x/1.html", CNINFO)
    assert n1 is not None
    # 去重键防重复推送
    n2 = ma_analyzer.fast_push_raw(conn, "中国巨石：停产公告", "http://x/1.html", CNINFO)
    assert n2 is None
    row = conn.execute("SELECT * FROM notification WHERE notif_id = ?", (n1,)).fetchone()
    assert row["channel"] == "web" and row["priority"] == "p1"


# ---- POL-002/003：dispatcher 投递、退避、未知通道失败 ----
def test_pol002_dispatcher(conn):
    sent = []
    disp = ma_outbox.Dispatcher(conn, senders={"web": lambda t, b: sent.append(t) or True})
    ma_outbox.enqueue(conn, "web", "t1", "b1", "k1")
    ma_outbox.enqueue(conn, "qq", "t2", "b2", "k2")        # 未接入通道
    r = disp.dispatch_pending()
    # v13 §14.2：通道未接入冻结 pending（deferred），不标 failed——QQ
    # 恢复后按优先级重试，不丢消息（OPS-002）
    assert r.sent == 1 and r.failed == 0 and r.deferred == 1 and sent == ["t1"]
    assert conn.execute("SELECT status FROM notification WHERE dedup_key='k2'").fetchone()[0] == "pending"


def test_pol003_retry_backoff(conn):
    calls = {"n": 0}
    def flaky(t, b):
        calls["n"] += 1
        return calls["n"] >= 2
    disp = ma_outbox.Dispatcher(conn, senders={"web": flaky})
    ma_outbox.enqueue(conn, "web", "t", "b", "k1")
    r1 = disp.dispatch_pending()
    assert r1.sent == 0 and r1.deferred == 1 and calls["n"] == 1
    r2 = disp.dispatch_pending()                            # 立即再投（测试不设等待）
    assert r2.sent == 1 and calls["n"] == 2


# ---- SIG-001：没有原始证据不生成信号 ----
def test_sig001_no_evidence_no_signal(conn):
    with pytest.raises(ma_signals.NoEvidenceError):
        ma_signals.create_signal(conn, event_id=str(uuid.uuid4()), doc_id=None,
                                 symbol="600176.SH", raw_direction=1,
                                 confidence=Decimal("0.7"), reasoning="传闻",
                                 model_env="CHEAP_MODEL")


# ---- SIG-002：信号可溯源到证据 ----
def test_sig002_signal_traceable(conn, tmp_path):
    col = Collector(conn, evidence_root=tmp_path / "evidence")
    doc = col.ingest(raw_doc())
    event_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO document_event(event_id, doc_id, symbol, event_type, importance,"
        " half_life_minutes, title, published_at, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (event_id, doc.doc_id, "600176.SH", "earnings", "high", 7200,
         "巨石停产", "2026-12-04", ma_db.utcnow()))
    conn.commit()
    sid = ma_signals.create_signal(conn, event_id, doc.doc_id, "600176.SH", 1,
                                   Decimal("0.65"), "供给收缩利多", "CHEAP_MODEL")
    trace = ma_signals.trace_signal(conn, sid)
    assert trace["document"]["doc_id"] == doc.doc_id
    assert trace["document"]["sha256"] and Path(trace["document"]["path"]).exists()


# ---- LLM-护栏：预算超限降级，快推不受影响 ----
def test_llm_budget_rules_only_and_alert(conn):
    def expensive(model_env, prompt, max_tokens):
        return ({"event_type": "other", "importance": "low", "title": "x"}, Decimal("25"))
    az = ma_analyzer.Analyzer(conn, call_llm=expensive, daily_budget_cny=Decimal("20"))
    r = az.analyze("classify", "p1", ma_analyzer.EVENT_SCHEMA)   # 花费 25 > 预算
    assert r.ok
    with pytest.raises(ma_analyzer.BudgetExceeded):
        az.analyze("classify", "p2", ma_analyzer.EVENT_SCHEMA)
    ma_analyzer.rules_only_and_alert(conn, "日预算 20 已用尽")
    rows = conn.execute("SELECT * FROM notification WHERE priority='p0'").fetchall()
    assert len(rows) == 1                                  # 告警只发一次（dedup 按日）


# ---- LLM-结构化：解析失败重试一次并留记录 ----
def test_llm_structured_output_required(conn):
    calls = {"n": 0}
    def bad_then_good(model_env, prompt, max_tokens):
        calls["n"] += 1
        if calls["n"] == 1:
            return ({"wrong_field": 1}, Decimal("0.01"))
        return ({"event_type": "policy", "importance": "high", "title": "t"}, Decimal("0.01"))
    az = ma_analyzer.Analyzer(conn, call_llm=bad_then_good)
    r = az.analyze("classify", "p", ma_analyzer.EVENT_SCHEMA)
    assert r.ok and calls["n"] == 2
    runs = conn.execute("SELECT COUNT(*) FROM llm_analysis_run").fetchone()[0]
    assert runs == 1                                       # 一条运行记录（重试合并）
    def always_bad(model_env, prompt, max_tokens):
        return ({"wrong": True}, Decimal("0.01"))
    az2 = ma_analyzer.Analyzer(conn, call_llm=always_bad)
    r2 = az2.analyze("classify", "p2", ma_analyzer.EVENT_SCHEMA)
    assert not r2.ok
    assert conn.execute("SELECT COUNT(*) FROM llm_analysis_run WHERE ok=0").fetchone()[0] == 1
