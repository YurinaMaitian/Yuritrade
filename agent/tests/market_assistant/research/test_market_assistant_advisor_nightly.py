"""Week 4：composer↔nightly 接线 + shadow 纪律。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant.advisor_nightly import (
    recommended_symbols, run_advisor_night, shadow_enabled)
from src.market_assistant.hypotheses import POLICY_DENSITY_ID, set_status, seed_policy_density


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _cand(grade="A", sym="600176.SH"):
    return {
        "symbol": sym, "date": "2026-12-05",
        "struct_annotation": {
            "type": "一买", "level": "日线", "trend_structure": "两中枢趋势",
            "divergence_state": "柱面积背驰", "struct_grade": grade,
            "xiaozhuanda": False, "provisional": False,
            "failure_modes": ["误判#2"],
            "evidence": "两中枢背驰（缠论，inspired_by）",
        },
        "levels": {"ZG": 31.48, "ZD": 26.0, "entry_ref": 25.24,
                   "invalidation": 25.24, "config_hash": "cfg:x",
                   "levels_source": "deterministic"},
    }


def test_night_tiering_persisted_and_sorted(tmp_path):
    """每晚批次：分档落 advisor_tiering（不可变快照），推荐档可查。"""
    c = _conn(tmp_path)
    res = run_advisor_night(c, "2026-12-06", [_cand("A"), _cand("C", "000823.SZ")])
    tiers = {r.tier for r in res}
    assert tiers == {"推荐", "回避"}
    n = c.execute("SELECT COUNT(*) FROM advisor_tiering WHERE night_id='2026-12-06'"
                  ).fetchone()[0]
    assert n == 2
    assert recommended_symbols(c, "2026-12-06") == ["600176.SH"]


def test_shadow_default_and_explicit_off(tmp_path):
    """shadow 默认 1；显式 MA_ADVISOR_SHADOW=0 才翻 0（且仍需 meta 审批，
    本函数只验开关语义，审批在配置层）。"""
    import os
    old = os.environ.pop("MA_ADVISOR_SHADOW", None)
    try:
        assert shadow_enabled() is True
        os.environ["MA_ADVISOR_SHADOW"] = "0"
        assert shadow_enabled() is False
        c = _conn(tmp_path)
        res = run_advisor_night(c, "2026-12-07", [_cand("A")])
        row = c.execute("SELECT shadow FROM advisor_tiering").fetchone()
        assert res[0].shadow is False and row[0] == 0
    finally:
        if old:
            os.environ["MA_ADVISOR_SHADOW"] = old
        else:
            os.environ.pop("MA_ADVISOR_SHADOW", None)


def test_nightly_screen_honest_label(tmp_path):
    """无缠论标注的初筛候选=观察档+诚实理由，不冒充结构评估。"""
    c = _conn(tmp_path)
    run_advisor_night(c, "2026-12-06", [], nightly_screen=["300308.SZ"])
    row = c.execute("SELECT tier, reason FROM advisor_tiering").fetchone()
    assert row["tier"] == "观察" and "未经结构层评估" in row["reason"]


def test_capital_uplift_end_to_end(tmp_path):
    """端到端：假设 active + xiaozhuanda + L1 → 回避档升观察（影子内）。"""
    c = _conn(tmp_path)
    seed_policy_density(c)
    set_status(c, POLICY_DENSITY_ID, "testing")
    set_status(c, POLICY_DENSITY_ID, "active", actor="user")
    cand = _cand("C")
    cand["struct_annotation"]["xiaozhuanda"] = True
    res = run_advisor_night(c, "2026-12-06", [cand],
                            capital_ctxs={"600176.SH": {
                                "xiaozhuanda_eligible": True,
                                "l1_active": True, "slope": "加速"}})
    assert res[0].tier == "观察"
    row = c.execute("SELECT policy_action FROM advisor_tiering WHERE"
                    " night_id='2026-12-06'").fetchone()
    assert row["policy_action"] == "density_uplift"
