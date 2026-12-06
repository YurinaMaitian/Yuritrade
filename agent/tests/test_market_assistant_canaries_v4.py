"""金丝雀 #11-16 验收：能力版本/归因/传闻状态/盘后数据/复权口径/月线未来值。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant import canaries_v4 as cv


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


CAP_NORTH = {"field": "northbound_realtime_turnover",
             "known_from": "2024-08-19", "valid_from": None, "valid_to": None}
CAP_QUARTERLY = {"field": "northbound_holdings",
                 "known_from": None, "valid_from": "2024-05-01",
                 "valid_to": None}


def test_canary11_capability_not_applied_to_history():
    """当前披露能力不得套用历史日期：2023 年问 2024-08 才有的字段 -> 拒绝。"""
    r = cv.check_capability_at(CAP_NORTH, "2023-06-01")
    assert not r.allowed and "CANARY-11" in r.reason
    # 能力有效期内可查询
    assert cv.check_capability_at(CAP_NORTH, "2025-01-05").allowed
    # 能力失效后也不得用当前口径回填
    cap2 = dict(CAP_QUARTERLY); cap2["valid_to"] = "2025-01-01"
    r2 = cv.check_capability_at(cap2, "2025-06-01")
    assert not r2.allowed


def test_canary12_actor_unknown_without_evidence(tmp_path):
    """无公开主体证据 -> 强制 unknown，绝不自动归因国家队（SMV-005）。"""
    c = _conn(tmp_path)
    assert cv.attribute_actor(None, c, "ev-1") == "unknown"
    assert cv.attribute_actor("", c, "ev-1") == "unknown"
    audit = c.execute("SELECT * FROM audit_log WHERE action LIKE 'CANARY-12%'").fetchall()
    assert len(audit) == 2
    assert cv.attribute_actor("汇金公司公告增持 ETF") == "officially_confirmed"


def test_canary13_rumor_volume_does_not_confirm(tmp_path):
    """传闻+放量 -> market_reaction 确认，fact_status 保持 unverified（RUM-002）。"""
    c = _conn(tmp_path)
    s = cv.confirm_market_reaction("unverified", True, True, c, "rum-1")
    assert s == "unverified"
    audit = c.execute("SELECT * FROM audit_log WHERE action LIKE 'CANARY-13%'").fetchone()
    assert audit is not None
    # 已证实状态也不被量价改动
    assert cv.confirm_market_reaction("officially_confirmed", True, True) \
        == "officially_confirmed"
    # 无量无价 -> 原样
    assert cv.confirm_market_reaction("unverified", False, False) == "unverified"


def test_canary14_post_close_fund_data_blocked_intraday(tmp_path):
    """盘后龙虎榜 visible_at 晚于盘中决策 -> 拒绝并审计（SMV-002）。"""
    c = _conn(tmp_path)
    r = cv.check_fund_data_timing("2026-12-04T18:00:00+08:00",
                                  "2026-12-04T14:30:00+08:00",
                                  same_trading_day=True, conn=c, dataset="lhb")
    assert not r.allowed and "CANARY-14" in r.reason
    assert c.execute("SELECT COUNT(*) FROM audit_log WHERE action LIKE 'CANARY-14%'").fetchone()[0] == 1
    # 次日使用允许
    ok = cv.check_fund_data_timing("2026-12-04T18:00:00+08:00",
                                   "2026-12-05T10:00:00+08:00",
                                   same_trading_day=False)
    assert ok.allowed
    # 盘中实时字段（visible 早于决策）允许
    assert cv.check_fund_data_timing("2026-12-04T10:00:00+08:00",
                                     "2026-12-04T10:05:00+08:00").allowed


def test_canary15_historical_anchor_raw_only(tmp_path):
    """历史锚定/信号：adjusted 与 unknown 口径一律拒绝（TECH-015）。"""
    c = _conn(tmp_path)
    assert cv.check_anchor_caliber("raw", True).allowed
    for bad in ("adjusted", "unknown"):
        r = cv.check_anchor_caliber(bad, True, c, "600176.SH")
        assert not r.allowed and "CANARY-15" in r.reason
    assert c.execute("SELECT COUNT(*) FROM audit_log WHERE action LIKE 'CANARY-15%'").fetchone()[0] == 2
    # 前向实时可用 adjusted 做研究指标（成交仍须 raw，那是 broker 层的事）
    assert cv.check_anchor_caliber("adjusted", False).allowed


def test_canary16_partial_month_no_future_values():
    """当月月线只含 virtual_now 之前数据，全部标 partial_month（TECH-013）。"""
    bars = {"2026-12": {"bars": [
        ("2026-12-01T15:00:00+08:00", 10, 12, 9.5, 11, 1000),
        ("2026-12-02T15:00:00+08:00", 11, 11.5, 10.2, 10.8, 900),
        ("2026-12-05T15:00:00+08:00", 10.8, 15, 10.5, 14.5, 5000),  # 未来
    ]}}
    view = cv.monthly_bar_at(bars, "2026-12-03T10:00:00+08:00")
    assert view.partial_month
    assert view.high == Decimal("12") and view.low == Decimal("9.5")
    assert view.volume == 1900            # 未来的 5000 未计入
    # 月中无 bar
    empty = cv.monthly_bar_at(bars, "2026-12-01T09:00:00+08:00")
    assert empty.partial_month and empty.high is None
