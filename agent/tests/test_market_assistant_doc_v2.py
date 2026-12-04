"""R2-步骤2：DOC-001~005 证据链强化验收。"""
from pathlib import Path
import hashlib
import json
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.sources.collector import (
    Collector, RawDocument, EvidenceRejectedError, EvidenceConflictError,
    EvidenceVerifyError, verify_evidence, sha256_bytes,
)

CNINFO = "cninfo_doc"
BODY_OK = "<html><body>正常公告正文，字数足够。</body></html>".encode("utf-8")
BODY_DUP = "<html><body>同一篇公告被两个 URL 指向</body></html>".encode("utf-8")
BODY_SHORT = "<html><body>正文</body></html>".encode("utf-8")
CAPTCHA = "<html>请滑动验证后继续访问</html>".encode("utf-8")


@pytest.fixture
def col(tmp_path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    yield conn, Collector(conn, evidence_root=tmp_path / "evidence"), tmp_path
    conn.close()


def doc(url="http://static.cninfo.com.cn/2026-12-04/a.html",
        content=BODY_OK, title="公告A", text=None, published="2026-12-04"):
    return RawDocument(source_id=CNINFO, source_url=url, title=title,
                       published_at=published, content=content,
                       content_type="text/html",
                       text=text.encode("utf-8") if isinstance(text, str) else text)


# ---- DOC-001：写后复读校验；篡改可被发现 ----
def test_doc001_write_verify(col):
    conn, c, tmp = col
    res = c.ingest(doc())
    ev = conn.execute("SELECT * FROM evidence_file WHERE doc_id = ?", (res.doc_id,)).fetchone()
    assert ev["verified"] == 1 and ev["byte_count"] == len(BODY_OK)
    Path(ev["path"]).write_bytes(b"tampered")
    with pytest.raises(EvidenceVerifyError):
        verify_evidence(Path(ev["path"]), ev["sha256"], ev["byte_count"])
    # 同 URL 同内容、不同标题 → 绕过冲突检查 → 命中"既有文件复读校验"分支
    with pytest.raises(EvidenceVerifyError):
        c.ingest(doc(url="http://static.cninfo.com.cn/2026-12-04/a.html",
                     title="公告A(转载)"))


# ---- DOC-002：空文件/错误页/验证码页阻断 + raw_bytes ----
def test_doc002_reject_empty_and_error_pages(col):
    conn, c, tmp = col
    with pytest.raises(EvidenceRejectedError):
        c.ingest(doc(content=b""))
    with pytest.raises(EvidenceRejectedError):
        c.ingest(doc(content=CAPTCHA))
    with pytest.raises(EvidenceRejectedError):
        c.ingest(doc(content="access denied".encode()))
    actions = [r["action"] for r in conn.execute("SELECT action FROM audit_log").fetchall()]
    assert "evidence_rejected" in actions


def test_doc002_raw_bytes_recorded(col):
    conn, c, tmp = col
    res = c.ingest(doc(content=BODY_SHORT))
    row = conn.execute("SELECT raw_bytes, sha256 FROM official_document WHERE doc_id = ?",
                       (res.doc_id,)).fetchone()
    assert row["raw_bytes"] == len(BODY_SHORT)
    assert row["sha256"] == sha256_bytes(BODY_SHORT)


# ---- DOC-003：不同 URL 同内容哈希 → 阻断告警 ----
def test_doc003_hash_conflict_blocked(col):
    conn, c, tmp = col
    c.ingest(doc(url="http://x/1.html", content=BODY_DUP, title="公告A"))
    with pytest.raises(EvidenceConflictError):
        c.ingest(doc(url="http://x/2.html", content=BODY_DUP, title="公告B"))
    row = conn.execute(
        "SELECT * FROM audit_log WHERE action = 'evidence_hash_conflict'").fetchone()
    assert row is not None and "new_url" in row["detail_json"]


# ---- DOC-004：内容版本变化 → document_content_version ----
def test_doc004_content_versioning(col):
    conn, c, tmp = col
    r1 = c.ingest(doc(text="第一版正文"))
    v1 = conn.execute("SELECT text_sha256 FROM official_document WHERE doc_id = ?",
                      (r1.doc_id,)).fetchone()["text_sha256"]
    assert v1 == sha256_bytes("第一版正文".encode("utf-8"))
    r2 = c.ingest(doc(text="第二版正文（更正）"))
    assert not r2.is_new and r2.content_version == 2
    versions = conn.execute(
        "SELECT version, text_sha256 FROM document_content_version WHERE doc_id = ?"
        " ORDER BY version", (r1.doc_id,)).fetchall()
    assert [(v["version"], v["text_sha256"]) for v in versions] == [
        (1, sha256_bytes("第一版正文".encode("utf-8"))),
        (2, sha256_bytes("第二版正文（更正）".encode("utf-8")))]
    cur = conn.execute("SELECT text_sha256 FROM official_document WHERE doc_id = ?",
                       (r1.doc_id,)).fetchone()
    assert cur["text_sha256"] == sha256_bytes("第二版正文（更正）".encode("utf-8"))


# ---- DOC-005：LLM 不可变上下文快照 ----
def test_doc005_context_snapshot(col):
    conn, c, tmp = col
    from src.market_assistant.llm import analyzer as ma_analyzer
    def fake_llm(env, prompt, max_tokens):
        return ({"event_type": "policy", "importance": "high", "title": "t"}, 0)
    az = ma_analyzer.Analyzer(conn, call_llm=fake_llm)
    r = az.analyze("classify", "测试输入", ma_analyzer.EVENT_SCHEMA)
    assert r.ok
    snap = conn.execute("SELECT * FROM model_context_snapshot").fetchone()
    assert snap["model_mode"] == "structured_extraction_only"
    payload = json.loads(snap["content_json"])
    assert payload["input_text"] == "测试输入"
    assert snap["content_hash"] == hashlib.sha256(
        snap["content_json"].encode()).hexdigest()
    run = conn.execute("SELECT run_id FROM llm_analysis_run WHERE run_id = ?",
                       (snap["run_id"],)).fetchone()
    assert run is not None


def test_doc005_llm_decision_mode_labelled(col):
    conn, c, tmp = col
    from src.market_assistant.llm import analyzer as ma_analyzer
    az = ma_analyzer.Analyzer(conn, call_llm=lambda e, p, m: ({"x": 1}, 0),
                              model_mode="llm_decision")
    r = az.analyze("p", "p", {"required": ["x"]})
    assert r.ok
    snap = conn.execute("SELECT model_mode FROM model_context_snapshot").fetchone()
    assert snap["model_mode"] == "llm_decision"   # 污染风险模式被显著标注留痕
