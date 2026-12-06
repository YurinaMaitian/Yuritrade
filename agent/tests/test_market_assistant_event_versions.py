"""§5.2 / EV-004 事件版本链验收：更正撤回澄清削弱原结论，历史信号不回改。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant import event_versions as ev


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _seed(conn, event_id="ev-1", title="关于中标 3.5 亿元项目的公告",
         published="2026-12-04T09:00:00+08:00"):
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256,"
                 " path, content_type, published_at, title, fetched_at, dedup_key)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?)",
                 ("d1", "s1", "http://x/1", "h1", "", "text/html",
                  published, title, ma_db.utcnow(), "k1"))
    conn.execute("INSERT INTO document_event(event_id, doc_id, symbol, event_type,"
                 " importance, half_life_minutes, title, published_at, created_at)"
                 " VALUES (?,?,?,?,?,?,?,?,?)",
                 (event_id, "d1", "600176.SH", "company_event", "high", 240,
                  title, published, ma_db.utcnow()))
    conn.execute("INSERT INTO signal(signal_id, event_id, doc_id, symbol, direction,"
                 " confidence, reasoning, model_env, status, created_at)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?)",
                 ("sig-1", event_id, "d1", "600176.SH", 1, 0.8, "测试",
                  "fixture", "active", ma_db.utcnow()))
    conn.commit()


def _new_doc(conn, doc_id, title, published):
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256,"
                 " path, content_type, published_at, title, fetched_at, dedup_key)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?)",
                 (doc_id, "s1", f"http://x/{doc_id}", f"h{doc_id}", "", "text/html",
                  published, title, ma_db.utcnow(), f"k{doc_id}"))
    conn.commit()


def test_classify_version_type():
    assert ev.classify_version_type("关于更正中标金额的公告", "company_event") == "correction"
    assert ev.classify_version_type("撤回本次增发申请", "company_event") == "withdrawal"
    assert ev.classify_version_type("澄清市场传闻", "company_event") == "clarification"
    assert ev.classify_version_type("收到交易所问询函", "company_event") == "inquiry"
    assert ev.classify_version_type("日常经营进展", "company_event") is None
    assert ev.classify_version_type("anything", "update") == "update"


def test_correction_weakens_original_and_signals(tmp_path):
    """EV-004：更正 → 建 v2 + 原事件 withdrawn + 活跃信号 weakened，历史行保留。"""
    c = _conn(tmp_path)
    _seed(c)
    _new_doc(c, "d2", "关于中标金额更正为 2.8 亿元的公告", "2026-12-05T09:00:00+08:00")
    r = ev.apply_version(c, "ev-1", "d2", "600176.SH", "company_event",
                         "关于中标金额更正为 2.8 亿元的公告",
                         "2026-12-05T09:00:00+08:00", "金额 3.5 亿 -> 2.8 亿")
    assert r.action == "weakened" and r.version == 2
    assert r.weakened_signals == 1
    old = c.execute("SELECT * FROM document_event WHERE event_id='ev-1'").fetchone()
    assert old["status"] == "withdrawn"
    new = c.execute("SELECT * FROM document_event WHERE event_id=?", (r.new_event_id,)).fetchone()
    assert new["version"] == 2 and new["supersedes_event_id"] == "ev-1"
    # 历史信号行仍在（不回改），仅 status 变化
    sig = c.execute("SELECT * FROM signal WHERE signal_id='sig-1'").fetchone()
    assert sig["status"] == "weakened" and sig["direction"] == 1
    # 版本链留痕
    assert c.execute("SELECT COUNT(*) FROM document_content_version").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM audit_log WHERE action='event_version_weakened'").fetchone()[0] == 1


def test_withdrawal_full_reversal(tmp_path):
    """撤回 → 原结论撤销。"""
    c = _conn(tmp_path)
    _seed(c)
    _new_doc(c, "d2", "撤回中标公告（交易对方违约）", "2026-12-05T10:00:00+08:00")
    r = ev.apply_version(c, "ev-1", "d2", "600176.SH", "company_event",
                         "撤回中标公告（交易对方违约）",
                         "2026-12-05T10:00:00+08:00", "中标撤回")
    assert r.action == "weakened"
    assert c.execute("SELECT status FROM document_event WHERE event_id='ev-1'").fetchone()[0] == "withdrawn"


def test_clarification_weakens(tmp_path):
    """澄清公告削弱原结论（传闻坐不实）。"""
    c = _conn(tmp_path)
    _seed(c, title="市场传闻公司获得大额订单")
    _new_doc(c, "d2", "澄清公告：目前无应披露未披露重大事项", "2026-12-05T11:00:00+08:00")
    r = ev.apply_version(c, "ev-1", "d2", "600176.SH", "rumor",
                         "澄清公告：目前无应披露未披露重大事项",
                         "2026-12-05T11:00:00+08:00", "传闻不实")
    assert r.action == "weakened" and r.weakened_signals == 1


def test_inquiry_flags_review_without_weakening(tmp_path):
    """问询函：标 needs_review，不直接削弱信号。"""
    c = _conn(tmp_path)
    _seed(c)
    _new_doc(c, "d2", "收到交易所关于中标事项的问询函", "2026-12-05T13:00:00+08:00")
    r = ev.apply_version(c, "ev-1", "d2", "600176.SH", "company_event",
                         "收到交易所关于中标事项的问询函",
                         "2026-12-05T13:00:00+08:00", "监管问询")
    assert r.action == "review_flagged"
    assert c.execute("SELECT status FROM document_event WHERE event_id='ev-1'").fetchone()[0] == "needs_review"
    assert c.execute("SELECT status FROM signal WHERE signal_id='sig-1'").fetchone()[0] == "active"


def test_version_chain_root_stable(tmp_path):
    """v3 建立在 v2 上时，supersedes 指向链头 ev-1，版本号递增。"""
    c = _conn(tmp_path)
    _seed(c)
    _new_doc(c, "d2", "关于更正中标金额的公告", "2026-12-05T09:00:00+08:00")
    r2 = ev.apply_version(c, "ev-1", "d2", "600176.SH", "company_event",
                          "关于更正中标金额的公告", "2026-12-05T09:00:00+08:00", "更正 1")
    _new_doc(c, "d3", "关于中标金额更正的补充说明", "2026-12-06T09:00:00+08:00")
    r3 = ev.apply_version(c, r2.new_event_id, "d3", "600176.SH", "company_event",
                          "关于中标金额更正的补充说明", "2026-12-06T09:00:00+08:00", "更正 2")
    assert r3.version == 3
    assert c.execute("SELECT supersedes_event_id FROM document_event WHERE event_id=?",
                     (r3.new_event_id,)).fetchone()[0] == "ev-1"
