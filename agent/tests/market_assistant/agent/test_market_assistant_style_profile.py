"""v5 §8.7 StyleProfile：硬边界/版本化/组合共享现金（STY-001~003）。"""

from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant.style_profile import (
    ADVISOR_PORTFOLIO_ACCOUNT, HARD_GROSS_MAX, HARD_SINGLE_NAME_MAX,
    ProfileError, StyleProfileSpec, create_profile, eligible_playbooks,
    ensure_advisor_account, get_active_profile, portfolio_capacity,
    predefined_profiles, update_profile)


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def test_sty001_hard_boundaries_enforced(tmp_path):
    """STY-001：激进配置不得突破硬风控；越界即拒绝。"""
    c = _conn(tmp_path)
    spec = predefined_profiles()["aggressive"]
    pid = create_profile(c, spec, user_confirmed=True)
    assert get_active_profile(c)["style_profile_id"] == pid
    with pytest.raises(ProfileError):
        create_profile(c, StyleProfileSpec(
            name="超激进", allowed_playbook_ids=("big_yang_hold_v1",),
            max_gross_exposure=HARD_GROSS_MAX + D("0.1"),
            max_single_name_exposure=D("0.05")))
    with pytest.raises(ProfileError):
        create_profile(c, StyleProfileSpec(
            name="超集中", allowed_playbook_ids=("big_yang_hold_v1",),
            max_gross_exposure=D("0.3"),
            max_single_name_exposure=HARD_SINGLE_NAME_MAX + D("0.05")))
    with pytest.raises(ProfileError):
        create_profile(c, StyleProfileSpec(
            name="幽灵策略", allowed_playbook_ids=("unregistered_v99",),
            max_gross_exposure=D("0.3"),
            max_single_name_exposure=D("0.05")))


def test_sty001_conservative_subset(tmp_path):
    """保守=子集映射：只允许回撤企稳+支撑退出。"""
    c = _conn(tmp_path)
    pid = create_profile(c, predefined_profiles()["conservative"],
                         user_confirmed=True)
    prof = c.execute("SELECT * FROM style_profile WHERE style_profile_id=?",
                     (pid,)).fetchone()
    assert set(eligible_playbooks(prof)) == {"pullback_reversion_v1",
                                             "support_break_exit_v1"}


def test_sty003_versioning(tmp_path):
    """STY-003：修改生成新版本，旧版本写 valid_to，历史不改写。"""
    c = _conn(tmp_path)
    pid1 = create_profile(c, predefined_profiles()["conservative"],
                          user_confirmed=True)
    pid2 = update_profile(c, pid1, predefined_profiles()["aggressive"],
                          user_confirmed=True)
    assert pid2 != pid1
    old = c.execute("SELECT valid_to, user_confirmed_at FROM style_profile"
                    " WHERE style_profile_id=?", (pid1,)).fetchone()
    assert old["valid_to"] is not None        # 旧版本封存
    new = c.execute("SELECT parent_version_id FROM style_profile"
                    " WHERE style_profile_id=?", (pid2,)).fetchone()
    assert new["parent_version_id"] == pid1
    assert get_active_profile(c)["style_profile_id"] == pid2


def test_sty002_shared_cash_capacity(tmp_path):
    """STY-002：组合账户共享现金；容量按共享账户实时暴露算，非各策略相加。"""
    c = _conn(tmp_path)
    eng = ensure_advisor_account(c, D("100000"))
    pid = create_profile(c, predefined_profiles()["aggressive"],
                         user_confirmed=True)
    prof = c.execute("SELECT * FROM style_profile WHERE style_profile_id=?",
                     (pid,)).fetchone()
    px = D("10")
    # 单标的上限 10% NAV = 10000 → 每标的最多 1000 股（各标的独立计算）
    qty, reason = portfolio_capacity(c, eng, "600176.SH", "2026-12-04", px, prof)
    assert reason == "ok" and qty == 1000
    qty2, _ = portfolio_capacity(c, eng, "000823.SZ", "2026-12-04", px, prof)
    assert qty2 == 1000                       # 新标的同样受单标的上限约束
    # 当日新买上限 15% NAV = 15000：先记一笔 15000 的买入 → 耗尽当日额度
    now = ma_db.utcnow()
    c.execute("INSERT INTO paper_order(order_id, account_id, client_order_id,"
              " signal_id, decision_id, symbol, side, order_type, quantity,"
              " limit_price, decision_ts, status, created_at, updated_at,"
              " receive_seq)"
              " VALUES ('o1', ?, 'c1', 's1', 'd1', '600176.SH', 'buy',"
              " 'limit', 1500, '10', '2026-12-04T15:00:00+08:00', 'filled',"
              " '2026-12-04T09:35:00+08:00', ?, 1)",
              (ADVISOR_PORTFOLIO_ACCOUNT, now))
    c.commit()
    qty3, reason3 = portfolio_capacity(c, eng, "300001.SZ", "2026-12-04", px, prof)
    assert qty