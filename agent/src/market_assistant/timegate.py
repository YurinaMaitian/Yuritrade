"""TimeGate：统一时间闸门（规格 v2 §4.3 / TIME-001~004）。

所有带时点语义的数据访问经此入口：
- as_of 缺失即 fail-closed（TIME-003）；
- 记录时间戳晚于 as_of → 阻断 + 审计（防未来数据）；
- 行情年龄超过 3×采集周期+5 秒标记 stale，禁止新成交（§8.1）；
- 盘后/非交易日公告：当晚可复盘、下一开市日前不可成交（TIME-004）；
- 历史交易日历推进（下一开市日，绝不 date+1）（TIME-002）。

回放（P6）的 ReplayDataGateway 在本类基础上叠加 run_id 维度与
replay_data_access/replay_leak_audit 落库。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Optional

from .db import audit, utcnow


class MissingAsOfError(Exception):
    """TIME-003：时点语义的数据访问缺少 as_of——fail-closed。"""


class FutureDataError(Exception):
    """记录时间戳晚于 as_of：未来数据，阻断并审计。"""


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


class TimeGate:
    """单连接时间闸门。日线口径用日期串（YYYY-MM-DD），行情用 ISO 时间。"""

    def __init__(self, conn: sqlite3.Connection,
                 quote_interval_seconds: int = 15,
                 market_close_hhmm: str = "15:00",
                 audit_enabled: bool = True):
        self.conn = conn
        self.quote_interval = quote_interval_seconds
        self.market_close = market_close_hhmm
        self.audit_enabled = audit_enabled

    def _log(self, action: str, detail: dict) -> None:
        if self.audit_enabled:
            audit(self.conn, action, actor="timegate", detail=detail)

    # -- TIME-003：as_of 强制 ----------------------------------------------

    def require_as_of(self, dataset: str, as_of: Optional[str],
                      actor: str = "system") -> str:
        """返回归一化 as_of；缺失即 fail-closed + 审计。"""
        if not as_of:
            self._log("timegate_missing_as_of", {"dataset": dataset, "actor": actor})
            raise MissingAsOfError(
                f"访问 {dataset} 必须提供 as_of（TIME-003 fail-closed）")
        return as_of

    def check_not_future(self, dataset: str, record_ts: str, as_of: Optional[str],
                         actor: str = "system") -> None:
        """record_ts 晚于 as_of → 未来数据，阻断。"""
        as_of = self.require_as_of(dataset, as_of, actor)
        if len(as_of) == 10:                      # 日期粒度：含当日全天
            as_of = as_of + "T23:59:59.999999"
        if record_ts > as_of:
            self._log("timegate_future_blocked",
                      {"dataset": dataset, "record_ts": record_ts, "as_of": as_of,
                       "actor": actor})
            raise FutureDataError(
                f"未来数据阻断：{dataset} 记录时间 {record_ts} > as_of {as_of}")

    # -- §8.1：行情过期 ------------------------------------------------------

    def quote_stale(self, source_ts: str, now_ts: Optional[str] = None) -> bool:
        """行情年龄 > 3×采集周期+5 秒 → stale（禁止产生新成交）。"""
        now_ts = now_ts or utcnow()
        age = (_parse(now_ts) - _parse(source_ts)).total_seconds()
        return age > 3 * self.quote_interval + 5

    # -- TIME-004：盘后公告权限 ---------------------------------------------

    def announcement_permission(self, published_at: str,
                                trade_date: Optional[str] = None) -> str:
        """返回 tradable / review_only。

        盘后（>= 收盘时间）或非交易日发布的官方公告：当晚可复盘可读，
        但下一开市日前不得用于新成交。
        """
        date_part = published_at[:10]
        time_part = published_at[11:16] if len(published_at) > 10 else "00:00"
        trade_date = trade_date or date_part
        open_ = self.is_session_open(trade_date)
        if not open_ or time_part >= self.market_close:
            return "review_only"
        return "tradable"

    # -- TIME-002：历史交易日历 ----------------------------------------------

    def is_session_open(self, trade_date: str) -> bool:
        row = self.conn.execute(
            "SELECT is_open FROM trading_calendar WHERE trade_date = ? AND market = 'cn_a'",
            (trade_date,)).fetchone()
        return bool(row["is_open"]) if row else False

    def next_session(self, trade_date: str) -> Optional[str]:
        """下一个开市日；日历无记录返回 None（调用方 fail-closed，不得 date+1）。"""
        row = self.conn.execute(
            "SELECT trade_date FROM trading_calendar WHERE market = 'cn_a'"
            " AND is_open = 1 AND trade_date > ? ORDER BY trade_date LIMIT 1",
            (trade_date,)).fetchone()
        return row["trade_date"] if row else None

    def previous_session(self, trade_date: str) -> Optional[str]:
        row = self.conn.execute(
            "SELECT trade_date FROM trading_calendar WHERE market = 'cn_a'"
            " AND is_open = 1 AND trade_date < ? ORDER BY trade_date DESC LIMIT 1",
            (trade_date,)).fetchone()
        return row["trade_date"] if row else None
