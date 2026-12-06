"""StyleProfile（规格 v5 §8.7）：个人投顾风格配置层。

- 保守/激进只能映射到已注册策略子集 + 允许范围内的仓位上限，
  不得突破系统硬安全边界（§9.4：单标的 ≤0.10、总仓位 ≤0.50、
  无杠杆无做空）、不得开放真实自动下单（STY-001）。
- 版本化：修改生成新版本和生效时间，历史信号/账户/回放不改写（STY-003）。
- 组合回放共享现金/风险/成交量：advisor_portfolio 账户统一撮合与
  对账，不把独立账户 NAV 相加冒充组合结果（STY-002 / §8.7）。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

# §9.4 系统硬上限（任何 StyleProfile 不得突破）
HARD_SINGLE_NAME_MAX = Decimal("0.10")
HARD_GROSS_MAX = Decimal("0.50")
HARD_DAILY_NEW_BUY_MAX = Decimal("0.15")

# 已注册策略（§8.4 族谱中本项目已实现的子集）
REGISTERED_PLAYBOOKS = ("big_yang_hold_v1", "trend_breakout_v1",
                        "pullback_reversion_v1", "support_break_exit_v1")

ADVISOR_PORTFOLIO_ACCOUNT = "advisor_portfolio"


@dataclass(frozen=True)
class StyleProfileSpec:
    name: str
    allowed_playbook_ids: tuple[str, ...]
    max_gross_exposure: Decimal
    max_single_name_exposure: Decimal


def predefined_profiles() -> dict[str, StyleProfileSpec]:
    """内置风格：保守=年线系+退出层+低仓位；激进=突破/大阳/回撤+顶格仓位。"""
    return {
        "conservative": StyleProfileSpec(
            name="保守",
            allowed_playbook_ids=("pullback_reversion_v1",
                                  "support_break_exit_v1"),
            max_gross_exposure=Decimal("0.30"),
            max_single_name_exposure=Decimal("0.05")),
        "aggressive": StyleProfileSpec(
            name="激进",
            allowed_playbook_ids=("big_yang_hold_v1", "trend_breakout_v1",
                                  "pullback_reversion_v1",
                                  "support_break_exit_v1"),
            max_gross_exposure=HARD_GROSS_MAX,
            max_single_name_exposure=HARD_SINGLE_NAME_MAX),
    }


class ProfileError(ValueError):
    """风格配置越界（STY-001）。 """


def create_profile(conn: sqlite3.Connection, spec: StyleProfileSpec,
                   user_confirmed: bool = False,
                   parent_version_id: Optional[str] = None) -> str:
    """创建风格版本；硬边界校验不通过即拒绝（STY-001）。

    user_confirmed=False 时记录保存但 user_confirmed_at 为空（不生效）。
    """
    if spec.max_single_name_exposure > HARD_SINGLE_NAME_MAX:
        raise ProfileError(
            f"单标的上限 {spec.max_single_name_exposure} 超过硬边界"
            f" {HARD_SINGLE_NAME_MAX}（STY-001）")
    if spec.max_gross_exposure > HARD_GROSS_MAX:
        raise ProfileError(
            f"总仓位上限 {spec.max_gross_exposure} 超过硬边界"
            f" {HARD_GROSS_MAX}（STY-001）")
    for pid in spec.allowed_playbook_ids:
        if pid not in REGISTERED_PLAYBOOKS:
            raise ProfileError(f"未注册策略不得进入风格: {pid}")
    pid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO style_profile(style_profile_id, version, name,"
        " user_confirmed_at, allowed_playbook_ids, excluded_playbook_ids,"
        " max_gross_exposure, max_single_name_exposure, valid_from, valid_to,"
        " parent_version_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, 1, spec.name,
         _now() if user_confirmed else None,
         json.dumps(list(spec.allowed_playbook_ids), ensure_ascii=False),
         json.dumps([p for p in REGISTERED_PLAYBOOKS
                     if p not in spec.allowed_playbook_ids],
                    ensure_ascii=False),
         str(spec.max_gross_exposure), str(spec.max_single_name_exposure),
         _now(), None, parent_version_id, _now()))
    conn.commit()
    return pid


def get_active_profile(conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM style_profile WHERE user_confirmed_at IS NOT NULL"
        " AND valid_to IS NULL ORDER BY created_at DESC LIMIT 1").fetchone()


def eligible_playbooks(profile: sqlite3.Row) -> list[str]:
    return json.loads(profile["allowed_playbook_ids"])


def update_profile(conn: sqlite3.Connection, profile_id: str,
                   spec: StyleProfileSpec, user_confirmed: bool = False) -> str:
    """修改=新版本：旧版本写 valid_to，新行挂 parent_version_id（STY-003）。

    历史信号/账户/回放开不改写。
    """
    old = conn.execute("SELECT * FROM style_profile WHERE style_profile_id=?",
                       (profile_id,)).fetchone()
    if old is None:
        raise KeyError(profile_id)
    conn.execute("UPDATE style_profile SET valid_to=? WHERE style_profile_id=?",
                 (_now(), profile_id))
    conn.commit()
    return create_profile(conn, spec, user_confirmed,
                          parent_version_id=profile_id)


# ---------------------------------------------------------------------------
# advisor_portfolio：共享现金/风险/成交量的组合回放（§8.7 / STY-002）
# ---------------------------------------------------------------------------

def ensure_advisor_account(conn: sqlite3.Connection,
                           initial_cash: Decimal = Decimal("100000")):
    """组合账户（各策略共享现金与成交量预算）。"""
    from .broker.engine import BrokerEngine, PaperAccount
    row = conn.execute("SELECT cash FROM paper_account WHERE account_id=?",
                       (ADVISOR_PORTFOLIO_ACCOUNT,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO paper_account(account_id, label,"
                     " initial_cash, cash, created_at) VALUES (?,?,?,?,?)",
                     (ADVISOR_PORTFOLIO_ACCOUNT, "advisor_portfolio（共享）",
                      str(initial_cash), str(initial_cash), _now()))
        conn.commit()
        cash = initial_cash
    else:
        cash = Decimal(str(row["cash"]))
    return BrokerEngine(PaperAccount(ADVISOR_PORTFOLIO_ACCOUNT, cash))


def portfolio_capacity(conn: sqlite3.Connection, engine,
                       symbol: str, trade_date: str,
                       px: Decimal, profile: sqlite3.Row) -> tuple[int, str]:
    """共享预算下单前检查：单标的/总仓位/当日新买上限 + 同标的冲突。

    返回 (可买数量, 原因码)；0 = 拒绝。不把各策略仓位相加后再判断——
    直接对共享账户实时计算暴露（STY-002）。
    """
    nav = engine.account.reconcile({symbol: px})["nav"]
    pos_val = engine.account.reconcile({symbol: px})["positions_value"]
    held_val = Decimal("0")
    for lot in [l for lst in engine.account.lots._lots.values() for l in lst]:
        if lot.symbol == symbol:
            held_val += lot.quantity * px
    max_sym = Decimal(str(profile["max_single_name_exposure"])) * nav
    room_sym = max_sym - held_val
    max_gross = Decimal(str(profile["max_gross_exposure"])) * nav
    room_gross = max_gross - Decimal(str(pos_val))
    room = min(room_sym, room_gross)
    if room <= 0:
        return 0, "risk_rejected"
    qty = int(room / px) // engine.lot_size * engine.lot_size
    # 当日新买上限
    day_spent = conn.execute(
        "SELECT COALESCE(SUM(quantity*limit_price),0) FROM paper_order"
        " WHERE account_id=? AND side='buy' AND substr(created_at,1,10)=?",
        (ADVISOR_PORTFOLIO_ACCOUNT, trade_date)).fetchone()[0]
    room_day = HARD_DAILY_NEW_BUY_MAX * nav - Decimal(str(day_spent))
    if room_day <= 0:
        return 0, "volume_budget"
    qty = min(qty, int(room_day / px) // engine.lot_size * engine.lot_size)
    return max(qty, 0), "ok"


def _now() -> str:
    from .db import utcnow
    return utcnow()
