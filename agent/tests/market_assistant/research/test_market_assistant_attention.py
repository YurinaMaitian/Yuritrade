"""§5.4 关注分验收：公式 / 未知因子不填默认值 / 未来数据拒绝 / 落库排序。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant import attention as att


@pytest.fixture
def conn(tmp_path: Path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    c.execute("INSERT INTO data_source(source_id, tier, base_url, enabled, config_json)"
              " VALUES ('cninfo_sse', 1, 'http://x', 1, '{}')")
    c.execute("INSERT INTO data_source(source_id, tier, base_url, enabled, config_json)"
              " VALUES ('media_l2', 2, 'http://y', 1, '{}')")
    c.execute("INSERT INTO data_source(source_id, tier, base_url, enabled, config_json)"
              " VALUES ('social_l3', 3, 'http://z', 1, '{}')")
    c.commit()
    yield c
    c.close()


WEIGHTS = {1: Decimal("1.0"), 2: Decimal("0.6"), 3: Decimal("0.2")}


def _mk_event(conn, event_id="ev-1", source_id="cninfo_sse", half_life=240):
    doc_id = f"doc-{event_id}"
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256,"
                 " path, content_type, published_at, title, fetched_at, dedup_key,"
                 " visible_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (doc_id, source_id, f"http://x/{event_id}", f"h-{event_id}", "",
                  "text/html", "2026-12-04T09:00:00+08:00", "公告",
                  ma_db.utcnow(), f"k-{event_id}", "2026-12-04T09:00:00+08:00"))
    conn.execute("INSERT INTO document_event(event_id, doc_id, symbol, event_type,"
                 " importance, half_life_minutes, title, published_at, created_at)"
                 " VALUES (?,?,?,?,?,?,?,?,?)",
                 (event_id, doc_id, "600176.SH", "company_event", "high",
                  half_life, "公告", "2026-12-04T09:00:00+08:00", ma_db.utcnow()))
    conn.commit()


def test_full_formula():
    """attention = |d|×m×r×trust×novelty×decay；signed 带方向号。"""
    f = att.AttentionFactors(
        direction=Decimal("1"), materiality=Decimal("0.8"),
        relevance=Decimal("0.5"), novelty=Decimal("1.0"),
        source_trust=Decimal("1.0"), source_tier=1,
        age_minutes=Decimal("240"), half_life_minutes=240,   # age=hl -> decay=0.5
        materiality_reason="大额回购", relevance_reason="持仓标的",
        novelty_reason="首次披露")
    s = att.compute_attention(f)
    assert s.computable
    assert s.decay == Decimal("0.5")
    assert s.attention == Decimal("1") * Decimal("0.8") * Decimal("0.5") \
        * Decimal("1.0") * Decimal("1.0") * Decimal("0.5")
    assert s.signed_attention == s.attention


def test_neutral_direction_signed_zero_but_computable():
    """中性事件 direction=0：signed=0 但 attention 可计算（风险排序仍可用）。"""
    f = att.AttentionFactors(
        direction=Decimal("0"), materiality=Decimal("0.9"),
        relevance=Decimal("0.9"), novelty=Decimal("0.9"),
        source_trust=Decimal("1.0"), source_tier=1,
        age_minutes=Decimal("0"), half_life_minutes=240)
    s = att.compute_attention(f)
    assert s.computable and s.attention == 0 and s.signed_attention == 0


def test_missing_factor_not_computable_no_default():
    """任一必要因子未知 -> 不可计算，attention=None（不得自动填 0/1）。"""
    f = att.AttentionFactors(
        direction=Decimal("1"), materiality=None,          # 模型未给出
        relevance=Decimal("0.5"), novelty=Decimal("1.0"),
        source_trust=Decimal("1.0"), source_tier=1,
        age_minutes=Decimal("10"), half_life_minutes=240)
    s = att.compute_attention(f)
    assert not s.computable
    assert s.attention is None and s.signed_attention is None
    assert any("materiality" in r for r in s.not_computable_reasons)


def test_decay_half_life_boundary():
    """age=半衰期 -> decay=0.5；age=0 -> decay=1。"""
    assert att.decay_factor(Decimal("240"), 240) == Decimal("0.5")
    assert att.decay_factor(Decimal("0"), 240) == Decimal("1")


def test_future_age_rejected():
    """事件年龄为负 = 未来数据，拒绝。"""
    with pytest.raises(att.AttentionError):
        att.decay_factor(Decimal("-1"), 240)
    f = att.AttentionFactors(
        direction=Decimal("1"), materiality=Decimal("1"),
        relevance=Decimal("1"), novelty=Decimal("1"),
        source_trust=Decimal("1"), source_tier=1,
        age_minutes=Decimal("-5"), half_life_minutes=240)
    with pytest.raises(att.AttentionError):
        att.compute_attention(f)


def test_factor_out_of_range_rejected():
    """因子越界 [0,1] 拒绝，不静默截断。"""
    f = att.AttentionFactors(
        direction=Decimal("1"), materiality=Decimal("1.5"),
        relevance=Decimal("0.5"), novelty=Decimal("1.0"),
        source_trust=Decimal("1.0"), source_tier=1,
        age_minutes=Decimal("10"), half_life_minutes=240)
    with pytest.raises(att.AttentionError):
        att.compute_attention(f)
    with pytest.raises(att.AttentionError):
        att.AttentionFactors(direction=Decimal("2")) and \
            att.compute_attention(att.AttentionFactors(
                direction=Decimal("2"), materiality=Decimal("1"),
                relevance=Decimal("1"), novelty=Decimal("1"),
                source_trust=Decimal("1"), source_tier=1,
                age_minutes=Decimal("1"), half_life_minutes=240))


def test_source_tier_weights():
    """L1=1.0 / L2=0.6 / L3=0.2；未知 tier -> None（不可计算）。"""
    assert att.source_trust_for_tier(1, WEIGHTS) == Decimal("1.0")
    assert att.source_trust_for_tier(2, WEIGHTS) == Decimal("0.6")
    assert att.source_trust_for_tier(3, WEIGHTS) == Decimal("0.2")
    assert att.source_trust_for_tier(None, WEIGHTS) is None
    assert att.source_trust_for_tier(9, WEIGHTS) is None


def test_score_event_persist_and_rank(conn):
    """score_event 落库：因子+理由+公式值；rank_events 按 signed 降序；
    不可计算事件排后；market_confirmation 独立存储不混入关注分。"""
    _mk_event(conn, "ev-1", "cninfo_sse")   # L1
    _mk_event(conn, "ev-2", "social_l3")   # L3
    s1 = att.score_event(conn, "ev-1", "2026-12-04T13:00:00+08:00", WEIGHTS, 1,
                         {"materiality": "0.8", "relevance": "0.5",
                          "novelty": "1.0", "materiality_reason": "大额回购",
                          "relevance_reason": "持仓", "novelty_reason": "首次"})
    assert s1.computable
    row = conn.execute("SELECT * FROM document_event WHERE event_id='ev-1'").fetchone()
    assert row["materiality"] == "0.8"
    assert row["materiality_reason"] == "大额回购"
    assert Decimal(row["attention"]) == s1.attention
    assert Decimal(row["signed_attention"]) == s1.signed_attention
    assert row["attention_computable"] == 1
    # ev-2：因子缺失 -> 不可计算，不填默认值
    s2 = att.score_event(conn, "ev-2", "2026-12-04T13:00:00+08:00", WEIGHTS, -1, {})
    assert not s2.computable
    row2 = conn.execute("SELECT * FROM document_event WHERE event_id='ev-2'").fetchone()
    assert row2["attention"] is None and row2["attention_computable"] == 0
    # 排序：可计算的在前（含 NULLS LAST 语义由查询保证）
    ranked = att.rank_events(conn, "2026-12-04T13:00:00+08:00")
    assert [r["event_id"] for r in ranked] == ["ev-1"]
    ranked_all = att.rank_events(conn, "2026-12-04T13:00:00+08:00",
                                 only_computable=False)
    assert ranked_all[0]["event_id"] == "ev-1"   # 可计算排前
    # market_confirmation 独立表
    cid = att.record_market_confirmation(conn, "ev-1", "volume",
                                         {"rvol_bar": 3.2})
    assert cid
    mc = conn.execute("SELECT * FROM market_confirmation WHERE event_id='ev-1'").fetchone()
    assert mc["kind"] == "volume"
