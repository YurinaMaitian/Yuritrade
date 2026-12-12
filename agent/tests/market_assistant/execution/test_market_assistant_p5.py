"""P5 验收测试：财务事实（PIT/防自欺）与产业链关系（评审流/传导/快照）。"""
from decimal import Decimal
from pathlib import Path
import uuid

import pytest

from src.market_assistant import db as ma_db
from src.market_assistant import fundamentals as ma_fin
from src.market_assistant import relations as ma_rel

DOC = "doc-fin-1"


@pytest.fixture
def conn(tmp_path: Path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    # 证据文档
    c.execute(
        "INSERT INTO official_document(doc_id, source_id, source_url, sha256, path,"
        " content_type, published_at, title, fetched_at, dedup_key) VALUES"
        " (?,?,?,?,?,?,?,?,?,?)",
        (DOC, "fixture", "http://x/fin", "b" * 64, str(tmp_path / "f.html"),
         "text/html", "2026-12-01", "年报", ma_db.utcnow(), "dk-fin"))
    # 三个事件节点
    for eid in ("ev-A", "ev-B", "ev-C", "ev-D"):
        c.execute(
            "INSERT INTO document_event(event_id, doc_id, symbol, event_type, importance,"
            " half_life_minutes, title, published_at, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (eid, DOC, None, "policy", "normal", 4320, eid, "2026-12-01", ma_db.utcnow()))
    c.commit()
    yield c
    c.close()


# ---- FIN-001：未知指标返回 None，不得自动变 0 ----
def test_fin001_unknown_returns_none(conn):
    assert ma_fin.get_fact(conn, "600176.SH", "2026-09-30", "revenue") is None


# ---- FIN-001b：无证据不入库 ----
def test_fin001b_no_evidence_refused(conn):
    with pytest.raises(ma_fin.NoEvidenceError):
        ma_fin.record_fact(conn, "600176.SH", "2026-09-30", "revenue",
                           Decimal("50000000"), "CNY", "2026-12-01", source_doc_id=None)


# ---- FIN-002：PIT 版本化——按公告日生效，旧版本可重放 ----
def test_fin002_pit_versioning(conn):
    ma_fin.record_fact(conn, "600176.SH", "2026-09-30", "revenue",
                       Decimal("48000000"), "CNY", "2026-10-28", source_doc_id=DOC)
    ma_fin.record_fact(conn, "600176.SH", "2026-09-30", "revenue",
                       Decimal("50000000"), "CNY", "2026-12-01", source_doc_id=DOC)
    # 10-31 时点只能看到旧值；12-01 之后是新值
    assert ma_fin.get_fact(conn, "600176.SH", "2026-09-30", "revenue", as_of="2026-10-31") == Decimal("48000000")
    assert ma_fin.get_fact(conn, "600176.SH", "2026-09-30", "revenue", as_of="2026-12-02") == Decimal("50000000")
    versions = conn.execute(
        "SELECT COUNT(*) FROM financial_fact WHERE symbol='600176.SH'").fetchone()[0]
    assert versions == 2                     # 旧版本保留，不覆盖


# ---- REL-001：待评审关系不参与传导 ----
def test_rel001_pending_not_transitive(conn):
    ma_rel.propose_relation(conn, "ev-A", "ev-B", "supply_chain", Decimal("0.8"))
    assert ma_rel.affected_events(conn, "ev-A") == {}


# ---- REL-002：批准后传导，max_hops=2 ----
def test_rel002_approved_transitive_two_hops(conn):
    ma_rel.propose_relation(conn, "ev-A", "ev-B", "supply_chain", Decimal("0.8"))
    ma_rel.propose_relation(conn, "ev-B", "ev-C", "supply_chain", Decimal("0.6"),
                            reviewer="user-x")
    ma_rel.propose_relation(conn, "ev-C", "ev-D", "supply_chain", Decimal("0.5"),
                            reviewer="user-x")
    # A→B 仍待评审：A 出发无传导
    assert ma_rel.affected_events(conn, "ev-A") == {}
    # 批准 A→B 后：A 可传导到 B(1跳)、C(2跳)，但到不了 D(3跳，超出 max_hops)
    ma_rel.review_relation(conn, "ev-A", "ev-B", "supply_chain", True, "user-x")
    assert ma_rel.affected_events(conn, "ev-A") == {"ev-B": 1, "ev-C": 2}
    assert ma_rel.affected_events(conn, "ev-A", max_hops=3) == {"ev-B": 1, "ev-C": 2, "ev-D": 3}


# ---- REL-002b：拒绝的关系不传导；重复评审报错 ----
def test_rel002b_reject_and_double_review(conn):
    ma_rel.propose_relation(conn, "ev-A", "ev-B", "substitute", Decimal("0.3"))
    ma_rel.review_relation(conn, "ev-A", "ev-B", "substitute", False, "user-x")
    assert ma_rel.affected_events(conn, "ev-A") == {}
    with pytest.raises(ma_rel.ReviewRequired):
        ma_rel.review_relation(conn, "ev-A", "ev-B", "substitute", True, "user-x")


# ---- REL-003：markdown 快照 ----
def test_rel003_markdown_snapshot(conn):
    ma_rel.propose_relation(conn, "ev-A", "ev-B", "supply_chain", Decimal("0.8"))
    ma_rel.propose_relation(conn, "ev-B", "ev-C", "sector", Decimal("0.4"),
                            reviewer="user-x")
    md = ma_rel.export_markdown_snapshot(conn)
    assert "ev-A" in md and "supply_chain" in md and "review_pending" in md
    assert "| 事件 | 关联事件 | 类型 | 权重 | 状态 |" in md
