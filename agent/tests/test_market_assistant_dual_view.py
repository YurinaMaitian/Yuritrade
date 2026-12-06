"""DEC-002/003/005：双视图必填 / 无新证据翻转检测 / Reviewer 不阻断风险退出。"""

from __future__ import annotations

from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant.dual_view import (
    DualViewError, record_views, reviewer_verdict)


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def test_divergence_class_whitelist(tmp_path):
    c = _conn(tmp_path)
    with pytest.raises(DualViewError):
        record_views(c, "dec-1", "接受", "接受", "JUST_BECAUSE")


def test_views_required(tmp_path):
    c = _conn(tmp_path)
    with pytest.raises(DualViewError):
        record_views(c, "dec-1", "", "持有", "NEW_EVENT_VERSION")


def test_flip_without_new_evidence_flagged(tmp_path):
    """同一 decision 先接受后拒绝，归因 NO_MATERIAL_CHANGE → 翻转+送审。"""
    c = _conn(tmp_path)
    r1 = record_views(c, "dec-1", "空仓视角：接受新开仓",
                      "持仓视角：维持", "NEW_EVENT_VERSION")
    assert r1.flip_flag is False
    r2 = record_views(c, "dec-1", "空仓视角：拒绝新开仓",
                      "持仓视角：退出", "NO_MATERIAL_CHANGE")
    assert r2.flip_flag is True and r2.needs_reviewer
    n = c.execute("SELECT COUNT(*) FROM audit_log WHERE"
                  " action='decision_flip_without_new_evidence'").fetchone()[0]
    assert n == 1


def test_flip_with_real_reason_not_flagged(tmp_path):
    """有真实归因（事件版本/价格失效）的反转不标 flip——正常翻转。"""
    c = _conn(tmp_path)
    record_views(c, "dec-2", "接受", "持有", "NO_MATERIAL_CHANGE")
    r = record_views(c, "dec-2", "拒绝", "退出", "NEW_EVENT_VERSION")
    assert r.flip_flag is False


def test_same_direction_no_flip(tmp_path):
    c = _conn(tmp_path)
    record_views(c, "dec-3", "接受", "持有", "NO_MATERIAL_CHANGE")
    r = record_views(c, "dec-3", "接受", "持有", "NO_MATERIAL_CHANGE")
    assert r.flip_flag is False


def test_reviewer_verdict_recorded_not_rewrite(tmp_path):
    """Reviewer 结论落审计，不改写历史视图行（RVW-004）。"""
    c = _conn(tmp_path)
    r = record_views(c, "dec-4", "接受", "持有", "NO_MATERIAL_CHANGE")
    reviewer_verdict(c, r.view_id, "overturn", "论证不足")
    row = c.execute("SELECT flat_view FROM position_view WHERE view_id=?",
                      (r.view_id,)).fetchone()
    assert row["flat_view"] == "接受"              # 原样保留
    n = c.execute("SELECT COUNT(*) FROM audit_log WHERE"
                  " action='flip_review_verdict'").fetchone()[0]
    assert n == 1
    with pytest.raises(DualViewError):
        reviewer_verdict(c, r.view_id, "approve", "x")


def test_risk_exit_never_blocked_by_flip_audit(tmp_path):
    """DEC-005：翻转审计不得阻断预设风险退出——翻转行存在时，
    风险退出动作（PRICE_OR_STRUCTURE_INVALIDATION 归因）仍正常记录。"""
    c = _conn(tmp_path)
    record_views(c, "dec-5", "接受", "持有", "NO_MATERIAL_CHANGE")
    record_views(c, "dec-5", "拒绝", "退出", "NO_MATERIAL_CHANGE")  # 翻转
    r3 = record_views(c, "dec-5", "拒绝", "退出",   # 支撑跌破=预设风险退出
                      "PRICE_OR_STRUCTURE_INVALIDATION")
    assert r3.flip_flag is False                    # 退出不是翻转，不触发审查阻断
