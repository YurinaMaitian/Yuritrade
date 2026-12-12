"""v21 推送渲染层 + 双群路由：决策文案/路由/运维群分离。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant.notifications.push_render import (
    CHANNEL_OPS, CHANNEL_STRATEGY, render_brief_push, render_decision_push,
    route_channel)


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _mk_plan(c):
    now = ma_db.utcnow()
    c.execute("INSERT OR IGNORE INTO official_document(doc_id, source_id,"
              " source_url, sha256, path, content_type, published_at, title,"
              " fetched_at, dedup_key) VALUES ('tech:det','system','',"
              " 'tech-det-v1','','text/plain','1970-01-01T00:00:00+00:00',"
              " '技术信号源', ?, 'tech:det')", (now,))
    c.execute("INSERT OR IGNORE INTO document_event(event_id, doc_id, symbol,"
              " event_type, importance, half_life_minutes, title, published_at,"
              " created_at) VALUES ('ev:tech:det','tech:det',NULL,'other','low',"
              " 240,'技术信号源','1970-01-01T00:00:00+00:00', ?)", (now,))
    c.execute("INSERT INTO signal(signal_id, event_id, doc_id, symbol, direction,"
              " confidence, reasoning, model_env, status, created_at)"
              " VALUES ('sig-1','ev:tech:det','tech:det','600176.SH',1,1.0,"
              " 't','fixture','active',?)", (ma_db.utcnow(),))
    c.execute("INSERT INTO entry_plan(entry_plan_id, signal_id, playbook_id,"
              " playbook_version, symbol, side, zone_lower_raw, zone_upper_raw,"
              " trigger_definition, reference_price_raw, invalidation_price_raw,"
              " valid_from, valid_until, feature_snapshot_hash, config_hash,"
              " created_at)"
              " VALUES ('plan-1','sig-1','big_yang_hold_v1','v1','600176.SH',"
              " 'buy','26.5','27.0','','26.2','26.0',"
              " '2026-12-05T15:00:00+08:00','2026-12-06T23:59:59+08:00',"
              " 'h','c', ?)", (ma_db.utcnow(),))
    c.commit()


def test_render_approve_includes_plan_brief(tmp_path):
    c = _conn(tmp_path)
    _mk_plan(c)
    t, b = render_decision_push(c, "600176.SH", "APPROVE", None, "plan-1")
    assert "✅" in t
    assert "big_yang_hold_v1" in b and "26.5 ~ 27.0" in b
    assert "26.0" in b                     # 失效价入文案


def test_render_veto_with_reason_text(tmp_path):
    c = _conn(tmp_path)
    _mk_plan(c)
    t, b = render_decision_push(c, "600176.SH", "VETO", "EVIDENCE_CONFLICT",
                                "plan-1", reason_text="量比不足疑似出货")
    assert "🚫" in t and "量比不足疑似出货" in b and "EVIDENCE_CONFLICT" not in t
    t2, b2 = render_decision_push(c, "600176.SH", "VETO", "EVIDENCE_CONFLICT", "plan-1")
    assert "EVIDENCE_CONFLICT" in b2      # 无人话理由时回落到原因码


def test_render_no_decision_keeps_code(tmp_path):
    c = _conn(tmp_path)
    t, b = render_decision_push(c, "600176.SH", "NO_DECISION", "STALE_QUOTE", None)
    assert "⏸️" in t and "STALE_QUOTE" in b


def test_route_channel_rules(tmp_path):
    """双群路由：P0/P1 必达策略群；可行动（APPROVE）进策略群；
    NO_DECISION/简报一律运维群。"""
    assert route_channel("p0", actionable=False) == CHANNEL_STRATEGY
    assert route_channel("p1", actionable=True) == CHANNEL_STRATEGY
    assert route_channel("p2", actionable=True) == CHANNEL_STRATEGY
    assert route_channel("p1", actionable=False) == CHANNEL_STRATEGY  # P1 必达策略群
    assert route_channel("p2", actionable=False) == CHANNEL_OPS   # 简报/降级
    assert route_channel("p3", actionable=True) == CHANNEL_STRATEGY  # p3 可行动也进策略群


def test_render_brief(tmp_path):
    t, b = render_brief_push("盘后复盘 2026-12-05", "初筛候选 5 只")
    assert t.startswith("📋") and "5 只" in b
