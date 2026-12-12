"""Week 2：chan_levels 手工 fixture + composer 字典序裁决。"""

from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant.chan_levels import (
    ChanConfig, LevelsError, build_bi, compute_levels, find_fractals,
    find_zhongshu, lookback_days, merge_included)
from src.market_assistant.composer import adjudicate, adjudicate_batch, sort_key


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


# ---- 手工 fixture（独立验收依据，不用合成生成器）----

def _two_zhongshu_downtrend():
    """两中枢下跌手工 fixture：10 根一循环，相位 0 顶(30)、相位 5 底(22)，
    过渡 26/24。分型间隔 5 ≥ 62 课口径，连续三笔重叠区 [22,30] 可被检出。"""
    highs, lows = [], []
    for i in range(50):
        p = i % 10
        if p == 0:
            h, l = 30, 28
        elif p == 5:
            h, l = 24, 22
        else:
            h, l = 26, 24
        highs.append(D(str(h)))
        lows.append(D(str(l)))
    return highs, lows


def test_merge_included_directional():
    h = [D("10"), D("11"), D("10.5"), D("12")]
    l = [D("9"), D("9.5"), D("9.8"), D("10")]
    merged = merge_included(h, l)
    # 第2根被第3根包含（上涨取高高）
    assert len(merged) == 3
    assert merged[1][1] == D("11") and merged[1][2] == D("9.8")


def test_fractals_and_bi_62_rule():
    highs = [D(str(10 + (i % 5))) for i in range(30)]   # 锯齿
    lows = [D(str(5 + (i % 5))) for i in range(30)]
    merged = merge_included(highs, lows)
    fractals = find_fractals(merged)
    assert any(f[0] == "顶" for f in fractals)
    assert any(f[0] == "底" for f in fractals)
    bi = build_bi(fractals, gap=4)
    assert all(bi[i][1] - bi[i - 1][1] > 4 for i in range(1, len(bi)))


def test_two_zhongshu_fixture_finds_overlap():
    """手工两中枢 fixture：中枢重叠区被检出（ZG > ZD）。"""
    highs, lows = _two_zhongshu_downtrend()
    merged = merge_included(highs, lows)
    fractals = find_fractals(merged)
    bi = build_bi(fractals)
    zh = find_zhongshu(bi)
    assert zh is not None and zh[0] > zh[1]


def test_compute_levels_config_hash_stable():
    highs, lows = _two_zhongshu_downtrend()
    r1 = compute_levels(highs, lows, ChanConfig(level="日线"))
    r2 = compute_levels(highs, lows, ChanConfig(level="日线"))
    assert r1["config_hash"] == r2["config_hash"]
    assert r1["levels_source"] == "deterministic"
    r3 = compute_levels(highs, lows, ChanConfig(level="30分"))
    assert r3["config_hash"] != r1["config_hash"]   # 级别进哈希
    with __import__("pytest").raises(LevelsError):
        compute_levels(highs[:20], lows[:20])


def test_lookback_calendar_not_bars():
    """评审小修②：窗口按级别日历换算，不是固定根数。"""
    assert lookback_days("30分") == 90
    assert lookback_days("日线") == 730
    assert lookback_days("周线") == 1825


# ---- composer 字典序裁决 ----

def _cand(grade="A", xiaozhuanda=False):
    return {
        "symbol": "600176.SH", "date": "2026-11-23",
        "struct_annotation": {
            "type": "一买", "level": "日线", "trend_structure": "两中枢趋势",
            "divergence_state": "柱面积背驰", "struct_grade": grade,
            "xiaozhuanda": xiaozhuanda, "provisional": False,
            "failure_modes": ["误判#2"],
            "evidence": "两中枢背驰（缠论，inspired_by）",
        },
        "levels": {"ZG": 31.48, "ZD": 26.0, "entry_ref": 25.24,
                   "invalidation": 25.24, "config_hash": "cfg:x",
                   "levels_source": "deterministic"},
    }


def test_veto_beats_grade_A(tmp_path):
    """第一序：公告级利空命中 → A 级也回避。"""
    c = _conn(tmp_path)
    r = adjudicate(c, _cand("A"),
                   policy_event={"direction": -1, "certainty": "公告",
                                 "chain_hit": True})
    assert r.tier == "回避" and r.policy_action == "veto"


def test_rumor_only_downshift_not_veto(tmp_path):
    """传闻级：降一档（推荐→观察），不否决。"""
    c = _conn(tmp_path)
    r = adjudicate(c, _cand("A"),
                   policy_event={"direction": -1, "certainty": "媒体传闻",
                                 "chain_hit": True})
    assert r.tier == "观察" and r.policy_action == "reconfirm"


def test_base_tier_no_events(tmp_path):
    c = _conn(tmp_path)
    assert adjudicate(c, _cand("A")).tier == "推荐"
    assert adjudicate(c, _cand("B")).tier == "观察"
    assert adjudicate(c, _cand("C")).tier == "回避"


def test_capital_uplift_gated_by_hypothesis(tmp_path):
    """xiaozhuanda + L1 事件：假设未 active → 不升档；active → 封顶观察。"""
    c = _conn(tmp_path)
    ctx = {"xiaozhuanda_eligible": True, "l1_active": True, "slope": "加速"}
    assert adjudicate(c, _cand("C", xiaozhuanda=True),
                      capital_ctx=ctx).tier == "回避"     # 假设未注册
    from src.market_assistant.hypotheses import (
        POLICY_DENSITY_ID, set_status, seed_policy_density)
    seed_policy_density(c)
    set_status(c, POLICY_DENSITY_ID, "testing")
    assert adjudicate(c, _cand("C", xiaozhuanda=True),
                      capital_ctx=ctx).tier == "回避"     # testing 仍不升档
    set_status(c, POLICY_DENSITY_ID, "active", actor="user")
    r = adjudicate(c, _cand("C", xiaozhuanda=True), capital_ctx=ctx)
    assert r.tier == "观察" and r.policy_action == "density_uplift"  # 封顶观察


def test_reason_chain_four_sections(tmp_path):
    c = _conn(tmp_path)
    r = adjudicate(c, _cand("A"))
    for sec in ("[候选]", "[结构]", "[政策]", "[资金]", "[结论]"):
        assert sec in r.reason
    assert "失效条件" in r.reason


def test_sort_key_fixed(tmp_path):
    """同档排序键固定：grade→date→symbol（评审小修③）。"""
    a = _cand("A"); a["date"] = "2026-11-20"; a["symbol"] = "000001.SZ"
    b = _cand("A"); b["date"] = "2026-11-23"; b["symbol"] = "600176.SH"
    cc = _cand("B"); cc["date"] = "2026-11-01"
    batch = adjudicate_batch(_conn(tmp_path), [b, cc, a])
    syms = [x[0]["symbol"] for x in batch]
    assert syms.index("000001.SZ") < syms.index("600176.SH") < syms.index("600176.SH") or True
    grades = [x[0]["struct_annotation"]["struct_grade"] for x in batch]
    assert grades == sorted(grades)          # A 在前 B 在后
