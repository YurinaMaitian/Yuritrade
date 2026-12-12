"""Week 1：三层融合 v0.2 —— 打标字段校验 + policy_density 假设注册。"""

from __future__ import annotations

from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant.chan_candidate import (
    CandidateSchemaError, is_policy_uplift_eligible, validate_candidate)
from src.market_assistant.hypotheses import (
    POLICY_DENSITY_ID, HypothesisError, active_threshold, record_validation,
    register_hypothesis, seed_policy_density, set_status)


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _good(ann_over=None, levels_over=None):
    cand = {
        "symbol": "600176.SH", "date": "2026-11-23",
        "struct_annotation": {
            "type": "一买", "level": "日线", "trend_structure": "两中枢趋势",
            "divergence_state": "柱面积背驰", "struct_grade": "A",
            "xiaozhuanda": False, "provisional": False,
            "failure_modes": ["误判#2"],
            "evidence": "两中枢下跌趋势背驰（缠论，inspired_by）",
        },
        "levels": {"ZG": 31.48, "ZD": 26.0, "entry_ref": 25.24,
                   "invalidation": 25.24, "config_hash": "cfg:chan:v1",
                   "levels_source": "deterministic"},
    }
    if ann_over:
        cand["struct_annotation"].update(ann_over)
    if levels_over:
        cand["levels"].update(levels_over)
    return cand


def test_schema_accepts_good_candidate(tmp_path):
    c = _conn(tmp_path)
    assert validate_candidate(_good())["struct_annotation"]["struct_grade"] == "A"


def test_llm_annotation_numbers_rejected(tmp_path):
    """数值铁律：LLM 栏含价位数字 → 拒（TECH-021）。"""
    with pytest.raises(CandidateSchemaError):
        validate_candidate(_good({"evidence": "跌破25.24则失效"}))
    with pytest.raises(CandidateSchemaError):
        validate_candidate(_good({"type": "一买26.2"}))


def test_levels_must_be_deterministic(tmp_path):
    with pytest.raises(CandidateSchemaError):
        validate_candidate(_good(levels_over={"levels_source": "llm"}))


def test_failure_modes_mandatory(tmp_path):
    with pytest.raises(CandidateSchemaError):
        validate_candidate(_good({"failure_modes": []}))


def test_provisional_no_levels(tmp_path):
    """防 repaint：未完成结构不得带价位。"""
    with pytest.raises(CandidateSchemaError):
        validate_candidate(_good({"provisional": True, "struct_grade": "C"}))


def test_xiaozhuanda_eligibility_boundary(tmp_path):
    assert is_policy_uplift_eligible(_good({"xiaozhuanda": True})) is True
    assert is_policy_uplift_eligible(_good()) is False              # 普通候选不升档
    assert is_policy_uplift_eligible(
        _good({"xiaozhuanda": True, "provisional": True})) is False  # provisional 不升档


def test_hypothesis_registration_and_threshold_gate(tmp_path):
    """policy_density 注册为 proposed；策略代码只能读 active 阈值。"""
    c = _conn(tmp_path)
    seed_policy_density(c)
    hid = c.execute("SELECT hypothesis_id FROM market_hypothesis").fetchone()[0]
    assert hid == POLICY_DENSITY_ID
    # proposed 状态：active_threshold 返回 None（策略不可用）
    assert active_threshold(c, hid) is None
    with pytest.raises(HypothesisError):
        set_status(c, hid, "active")     # 跳级不允许（proposed→testing→active）
    set_status(c, hid, "testing", actor="advisor-composer")
    vid = record_validation(c, hid, "shadow-week1",
                            {"density_mean": 2.1}, in_sample=False)
    assert vid
    # 回退不允许（testing→proposed）
    with pytest.raises(HypothesisError):
        set_status(c, hid, "proposed")
    set_status(c, hid, "active", actor="user-approval")
    th = active_threshold(c, hid)
    assert th["window_days"] == 20 and th["min_same_direction_l2"] == 3
    assert th["uplift_ceiling"] == "回避→观察"      # 升档上限钉死
