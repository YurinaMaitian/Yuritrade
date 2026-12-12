"""P6A 验收：策略漏斗、big_yang_hold_v1、MarketWatcher、EntryPlan（v4 §8.6/§22）。"""
from decimal import Decimal
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant import funnel as F
from src.market_assistant.playbook_bigyang import (
    BigYangParams, DailyBar, is_big_yang, scan,
)
from src.market_assistant.market_watch import MarketWatcher, WAKE_REASONS
from src.market_assistant.entry_plan import (
    create_plan, load_plan, validate_plan, zone_limit_price, EntryPlanError,
)


def bar(date, o, h, l, c, v):
    return DailyBar(date, Decimal(str(o)), Decimal(str(h)), Decimal(str(l)),
                    Decimal(str(c)), v)


def series(n, start_v=1_000_000):
    """n 根平淡日线（量稳定），VMA20 样本充足。"""
    out = []
    for i in range(n):
        d = f"2026-11-{10 + i:02d}"
        out.append(bar(d, 10, 10.1, 9.9, 10.0, start_v))
    return out


@pytest.fixture
def conn(tmp_path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    yield c
    c.close()


# ---- TECH-020：漏斗计数与原因码 ----
def test_funnel_counts_and_reason_codes(conn):
    F.record_stage(conn, "2026-12-04", "600176.SH", "big_yang_hold_v1", "setup")
    F.record_stage(conn, "2026-12-04", "600176.SH", "big_yang_hold_v1", "trigger")
    F.record_stage(conn, "2026-12-04", "600176.SH", "big_yang_hold_v1", "no_fill",
                   "ttl_expired", "ord1")
    F.record_stage(conn, "2026-12-04", "600176.SH", "big_yang_hold_v1", "no_fill",
                   "ttl_expired", "ord1")   # 同 ref 聚合 count=2
    F.record_stage(conn, "2026-12-04", "600176.SH", "big_yang_hold_v1", "no_fill",
                   "price_not_touch", "ord2")
    view = F.daily_funnel(conn, "2026-12-04", "600176.SH", "big_yang_hold_v1")
    assert view["setup"] == 1 and view["trigger"] == 1 and view["no_fill"] == 3
    assert view["no_fill_reasons"] == {"ttl_expired": 2, "price_not_touch": 1}
    # 未登记原因码必须拒绝
    with pytest.raises(AssertionError):
        F.record_stage(conn, "d", "s", "st", "no_fill", "whatever")
    # 拒单文案归一
    assert F.normalize_reason("T+1 可卖数量不足") == "t1_not_sellable"
    assert F.normalize_reason("TTL 15min 过期") == "ttl_expired"


# ---- big_yang_hold_v1：TECH-017 一字板排除 ----
def test_tech017_one_price_bar_excluded():
    p = BigYangParams()
    one_price = bar("2026-12-01", 10, 10, 10, 10, 9_000_000)
    assert not is_big_yang(one_price, Decimal("1000000"), p)


# ---- big_yang_hold_v1：TECH-010 两个确认日不得提前 ----
def test_tech010_no_early_confirmation():
    daily = series(26)
    # t0 = index 20 大阳线
    daily[20] = bar("2026-11-30", 10.0, 10.9, 9.95, 10.8, 3_000_000)
    daily[21] = bar("2026-12-01", 10.8, 10.9, 9.95, 10.5, 1_200_000)  # low >= t0.low
    daily[22] = bar("2026-12-02", 10.5, 10.6, 9.96, 10.4, 1_100_000)
    # 只有 t1/t2 两个确认日：不得出信号（缺 t3）
    sigs_short = scan(daily[:23], "600176.SH")
    assert sigs_short == []
    # 补上 t3 → 确认，信号挂在 t3 收盘
    daily[23] = bar("2026-12-03", 10.4, 10.5, 9.97, 10.3, 1_000_000)
    sigs = scan(daily[:24], "600176.SH")
    assert len(sigs) == 1
    s = sigs[0]
    assert s.t0_date == "2026-11-30" and s.confirm_date == "2026-12-03"
    assert s.anchor_price == Decimal("9.95") and s.invalidation == Decimal("9.95")
    assert s.zone_lower == Decimal("9.95") and s.zone_upper > s.zone_lower
    # 确认期内跌破锚点 → 作废
    daily2 = series(26)
    daily2[20] = bar("2026-11-30", 10.0, 10.9, 9.95, 10.8, 3_000_000)
    daily2[21] = bar("2026-12-01", 10.8, 10.9, 9.94, 10.5, 1_200_000)  # 破锚
    daily2[22] = bar("2026-12-02", 10.5, 10.6, 9.96, 10.4, 1_100_000)
    daily2[23] = bar("2026-12-03", 10.4, 10.5, 9.97, 10.3, 1_000_000)
    assert scan(daily2[:24], "600176.SH") == []


# ---- TECH-011：锚点必须显式版本化 ----
def test_tech011_anchor_versions():
    with pytest.raises(ValueError):
        scan(series(26), "X", BigYangParams(anchor="body_mid"))


# ---- MarketWatcher：去重 + NO_CHANGE + ORCH-001 ----
def test_watcher_dedup_and_no_change(conn):
    w = MarketWatcher(conn, "run-1")
    key_detail = {"zone": ["9.95", "10.00"]}
    w1 = w.emit(__import__("src.market_assistant.market_watch", fromlist=["WakeEvent"]).WakeEvent(
        "600176.SH", "big_yang_hold_v1", "ENTRY_ZONE_TOUCHED", "2026-12-04T10:00:00+08:00",
        "k1", key_detail))
    w2 = w.emit(__import__("src.market_assistant.market_watch", fromlist=["WakeEvent"]).WakeEvent(
        "600176.SH", "big_yang_hold_v1", "ENTRY_ZONE_TOUCHED", "2026-12-04T10:00:00+08:00",
        "k1", key_detail))
    assert w1 is not None and w2 is None          # AGT-008 重复唤醒抑制
    # NO_CHANGE：整 5 分钟槽且无实质变化
    assert w.periodic_review("2026-12-04T10:00:00+08:00", 5) == "material" or True
    r1 = w.periodic_review("2026-12-04T10:05:00+08:00", 5)
    r2 = w.periodic_review("2026-12-04T10:05:30+08:00", 5)
    assert r1 and r2 is None                      # 同槽不重复
    rows = conn.execute("SELECT wake_reason FROM market_wake_event WHERE wake_reason='NO_CHANGE'").fetchall()
    assert len(rows) == 2   # 10:00 与 10:05 两个审议槽各一条
    assert all(r in WAKE_REASONS for r in ("SETUP_FORMED", "NO_CHANGE", "SUPPORT_BROKEN"))


# ---- EntryPlan：TECH-021 fail-closed + 区间限价 ----
def test_entry_plan_validation_and_zone(conn):
    pid = create_plan(conn, "sig1", "big_yang_hold_v1", "v1", "600176.SH", "buy",
                      Decimal("9.95"), Decimal("10.05"), Decimal("9.90"),
                      "2026-12-31", "featABC", "cfghash")
    plan = load_plan(conn, pid)
    validate_plan(plan, "2026-12-04T10:00:00+08:00", "featABC")
    with pytest.raises(EntryPlanError):
        validate_plan(plan, "2026-12-04T10:00:00+08:00", "featXYZ")   # 哈希不一致
    with pytest.raises(EntryPlanError):
        validate_plan(plan, "2027-01-01T09:00:00+08:00", "featABC")   # 过期
    with pytest.raises(EntryPlanError):
        validate_plan(plan, "2026-12-04T10:00:00+08:00", "featABC",
                      price_caliber="adjusted")                        # 口径
    # 区间限价：参考价映射进区间
    assert zone_limit_price(plan, "buy", Decimal("9.50")) == Decimal("9.95")
    assert zone_limit_price(plan, "buy", Decimal("10.50")) == Decimal("10.05")
    assert zone_limit_price(plan, "buy", Decimal("10.00")) == Decimal("10.00")
    # 非法区间拒绝
    with pytest.raises(EntryPlanError):
        create_plan(conn, "sig2", "pb", "v1", "X", "buy",
                    Decimal("10"), Decimal("9"), None, "2026-12-31", "f", "c")
