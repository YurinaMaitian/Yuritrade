"""§5.1 去重第 3-4 级验收：SimHash 近似文本 + 事件聚类（不强合并）。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant import dedup_l34 as dd


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _doc(conn, doc_id, title, published_at, source_id="s1", dedup_key=None):
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256,"
                 " path, content_type, published_at, title, fetched_at, dedup_key)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?)",
                 (doc_id, source_id, f"http://x/{doc_id}", f"h{doc_id}", "",
                  "text/html", published_at, title, ma_db.utcnow(),
                  dedup_key or f"k-{doc_id}"))
    conn.commit()


def _event(conn, event_id, doc_id, symbol="600176.SH", event_type="company_event",
           published_at="2026-12-04T09:00:00+08:00"):
    conn.execute("INSERT INTO document_event(event_id, doc_id, symbol, event_type,"
                 " importance, half_life_minutes, title, published_at, created_at)"
                 " VALUES (?,?,?,?,?,?,?,?,?)",
                 (event_id, doc_id, symbol, event_type, "high", 240, "公告",
                  published_at, ma_db.utcnow()))
    conn.commit()


def test_simhash_stable_and_sensitive(tmp_path):
    """同一文本 simhash 稳定；改动一个数字汉明距离仍小但不为 0。"""
    a = dd.simhash64("公司公告：回购金额 5000 万元，占总股本 1.2%")
    assert a == dd.simhash64("公司公告：回购金额 5000 万元，占总股本 1.2%")
    b = dd.simhash64("公司公告：回购金额 6000 万元，占总股本 1.2%")
    assert 0 < dd.hamming(a, b) <= 10


def test_simhash_empty_text_zero(tmp_path):
    assert dd.simhash64("") == 0


def test_level3_near_duplicate_detected(tmp_path):
    """第 3 级：转载文（SimHash 高相似）找到原 doc，不另立身份。"""
    c = _conn(tmp_path)
    _doc(c, "d1", "关于全资子公司中标重大项目公告 金额 3.5 亿元", "2026-12-04T09:00:00+08:00")
    dd.store_simhash(c, "d1", "关于全资子公司中标重大项目公告 金额 3.5 亿元")
    near = dd.find_near_duplicate(
        c, "关于全资子公司中标重大项目公告 金额3.5亿元（转载）")
    assert near is not None and near.doc_id == "d1"
    assert near.distance <= dd.SIMHASH_RECALL_THRESHOLD
    assert near.jaccard >= dd.TOKEN_JACCARD_CONFIRM_MIN


def test_level3_unrelated_not_merged(tmp_path):
    c = _conn(tmp_path)
    _doc(c, "d1", "中标公告 金额 3.5 亿元", "2026-12-04T09:00:00+08:00")
    dd.store_simhash(c, "d1", "中标公告 金额 3.5 亿元")
    assert dd.find_near_duplicate(c, " entirely different topic 完全不同 宠物食品") is None


def test_level4_cluster_same_event(tmp_path):
    """第 4 级：实体+类型+数字+时间窗全满足 -> 并入同一簇，理由与置信度留痕。"""
    c = _conn(tmp_path)
    _doc(c, "d1", "中标 3.5 亿元项目", "2026-12-04T09:00:00+08:00")
    _event(c, "ev-1", "d1")
    _doc(c, "d2", "公司中标 3.5 亿元大单 午后涨停", "2026-12-04T11:00:00+08:00")
    _event(c, "ev-2", "d2")
    dec = dd.cluster_event(c, "ev-2")
    assert dec.action == "clustered"
    assert dec.cluster_id is not None
    assert dec.confidence is not None and dec.confidence >= Decimal("0.5")
    assert dec.reason and "Jaccard" in dec.reason
    # canonical 是先到的 ev-1
    assert dec.canonical_event_id == "ev-1"
    n = c.execute("SELECT COUNT(*) FROM event_cluster_member"
                  " WHERE cluster_id=?", (dec.cluster_id,)).fetchone()[0]
    assert n == 2


def test_level4_related_not_forced(tmp_path):
    """§5.1：窗内但数字重叠不足 / 数字够但超时 -> related，不强行合并。"""
    c = _conn(tmp_path)
    _doc(c, "d1", "中标 3.5 亿元项目", "2026-12-04T09:00:00+08:00")
    _event(c, "ev-1", "d1")
    # 同类型同时窗但无共同数字
    _doc(c, "d2", "公司发布新产品系列 无金额", "2026-12-04T10:00:00+08:00")
    _event(c, "ev-2", "d2")
    dec = dd.cluster_event(c, "ev-2")
    assert dec.action == "related"
    assert dec.cluster_id is None        # 未合并
    assert c.execute("SELECT COUNT(*) FROM event_cluster").fetchone()[0] == 0


def test_level4_symbol_must_match(tmp_path):
    """不同实体不聚类。"""
    c = _conn(tmp_path)
    _doc(c, "d1", "中标 3.5 亿元项目", "2026-12-04T09:00:00+08:00")
    _event(c, "ev-1", "d1", symbol="600176.SH")
    _doc(c, "d2", "中标 3.5 亿元项目", "2026-12-04T09:30:00+08:00")
    _event(c, "ev-2", "d2", symbol="000001.SZ")
    dec = dd.cluster_event(c, "ev-2")
    assert dec.action == "new"


def test_key_numbers_jaccard(tmp_path):
    assert dd.key_numbers("金额 3.5 亿元，占 1.2%") == {"3.5", "1.2"}
    j = dd.number_jaccard({"3.5", "1.2"}, {"3.5", "9.9"})
    assert j == Decimal("1") / Decimal("3")
    assert dd.number_jaccard(set(), {"1"}) == Decimal("0")
