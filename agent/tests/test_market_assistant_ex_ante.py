"""§22.9-22.10：买前论点必填项 / 建议有效期状态机 / 推送前复核。"""

from __future__ import annotations

from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant.ex_ante import (
    ThesisError, create_thesis, create_validity, pre_send_recheck, supersede)


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


GOOD = dict(
    decision_id="dec-1", symbol="600176.SH", playbook_id="big_yang_hold_v1",
    entry_plan_id="plan-1", as_of="2026-12-05T10:00:00+08:00",
    thesis_statement="大阳不破确认，回踩买入",
    why_now="t3 收盘确认低点锚定",
    supporting=["ev-1"], counter=["ev-2"],
    invalidation=[{"type": "price", "below": "26.0"}],
    hypothetical_view="已持有也接受：风险预算内，逻辑不变",
    position_revision="rev-1")


def test_thesis_required_fields(tmp_path):
    """DEC-001/002：论点/why_now/失效条件/假设持仓审查缺一即拒。"""
    c = _conn(tmp_path)
    tid = create_thesis(c, **GOOD)
    assert tid
    with pytest.raises(ThesisError):
        create_thesis(c, **{**GOOD, "thesis_statement": " "})
    with pytest.raises(ThesisError):
        create_thesis(c, **{**GOOD, "invalidation": []})
    with pytest.raises(ThesisError):
        create_thesis(c, **{**GOOD, "hypothetical_view": ""})
    # 反证可以为空列表（§9.1 支持/反对/未知/不行动，反证允许为空）
    tid2 = create_thesis(c, **{**GOOD, "counter": []})
    assert tid2


def test_validity_lifecycle(tmp_path):
    """有效期状态机：ACTIVE →（新事件/新行情/计划变化/超时）→ 各失效态。"""
    c = _conn(tmp_path)
    create_validity(c, "dec-1", "2026-12-05T10:00:00+08:00",
                    "2026-12-05T10:00:30+08:00", ["ev-1"], "rev-1",
                    "2099-12-31T23:59:59+08:00")
    ok = pre_send_recheck(c, "dec-1")
    assert ok.ok and ok.status == "ACTIVE"

    # 新事件晚于 as_of → NEEDS_RECONFIRM
    create_validity(c, "dec-2", "2026-12-05T10:00:00+08:00",
                    "2026-12-05T10:00:30+08:00", ["ev-1"], "rev-1",
                    "2099-12-31T23:59:59+08:00")
    r2 = pre_send_recheck(c, "dec-2", latest_event_ts="2026-12-05T11:00:00+08:00")
    assert not r2.ok and r2.status == "NEEDS_RECONFIRM"

    # 行情刷新 → STALE_DATA
    create_validity(c, "dec-3", "2026-12-05T10:00:00+08:00",
                    "2026-12-05T10:00:30+08:00", ["ev-1"], "rev-1",
                    "2099-12-31T23:59:59+08:00")
    r3 = pre_send_recheck(c, "dec-3", latest_quote_ts="2026-12-05T10:05:00+08:00")
    assert r3.status == "STALE_DATA"

    # 计划撤销 → SUPERSEDED
    create_validity(c, "dec-4", "2026-12-05T10:00:00+08:00",
                    "2026-12-05T10:00:30+08:00", ["ev-1"], "rev-1",
                    "2099-12-31T23:59:59+08:00")
    r4 = pre_send_recheck(c, "dec-4", plan_status="cancelled")
    assert r4.status == "SUPERSEDED"

    # 超时 → EXPIRED
    create_validity(c, "dec-5", "2026-12-05T10:00:00+08:00",
                    "2026-12-05T10:00:30+08:00", ["ev-1"], "rev-1",
                    "2026-12-05T10:01:00+08:00")
    r5 = pre_send_recheck(c, "dec-5")
    assert r5.status == "EXPIRED"


def test_supersede_keeps_history(tmp_path):
    """旧建议被取代后原样保留（不可改写），审计留痕。"""
    c = _conn(tmp_path)
    create_validity(c, "dec-old", "2026-12-05T10:00:00+08:00",
                    "2026-12-05T10:00:30+08:00", ["ev-1"], "rev-1",
                    "2099-12-31T23:59:59+08:00")
    supersede(c, "dec-old", "dec-new", "晚间公告重大变化")
    row = c.execute("SELECT * FROM decision_validity WHERE decision_id='dec-old'"
                    ).fetchone()
    assert row["status"] == "SUPERSEDED" and row["superseded_by"] == "dec-new"
    assert row["as_of"] == "2026-12-05T10:00:00+08:00"   # 原样未改
    n = c.execute("SELECT COUNT(*) FROM audit_log WHERE action='decision_superseded'"
                  ).fetchone()[0]
    assert n == 1
