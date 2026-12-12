"""双时钟（规格 v2 TIME-001 / RPL-008）。

- 回放系统只读 virtual_now；wall_now 只允许用于运维日志与时长度量，
  不得进入决策、特征、时间闸门或实验时间轴；
- 显式注入取墙钟函数（禁 freezegun、禁改系统时间）；
- 虚拟时钟单调：回拨即 ClockRolledBack（RPL-008）。
"""

from __future__ import annotations

from typing import Callable, Optional


class ClockError(Exception):
    """时钟基础异常。"""


class ClockRolledBack(ClockError):
    """RPL-008：虚拟时钟回拨探测——立即失败并留证据。"""


class DualClock:
    """双时钟。virtual_now 是实验时间轴上的唯一权威时间。"""

    def __init__(self, virtual_now: str, wall_now: Callable[[], str]):
        self._virtual = virtual_now
        self._last_virtual = virtual_now
        self._wall = wall_now

    # -- 读 -----------------------------------------------------------------

    def virtual_now(self) -> str:
        """实验/决策/特征/闸门唯一可用时间。"""
        return self._virtual

    def wall_now(self) -> str:
        """仅运维日志与耗时度量。调用方不得将其写入决策路径。"""
        return self._wall()

    # -- 推进 ----------------------------------------------------------------

    def advance_to(self, ts: str) -> None:
        """单调推进到 ts；回拨立即抛 ClockRolledBack。"""
        if ts < self._last_virtual:
            raise ClockRolledBack(
                f"虚拟时钟回拨：{self._last_virtual} → {ts}（RPL-008）")
        self._virtual = ts
        self._last_virtual = ts

    def advance_session(self, session_date: str, open_hhmm: str = "09:00") -> None:
        """推进到某开市日开盘（虚拟日内流程入口）。"""
        self.advance_to(f"{session_date}T{open_hhmm}:00+08:00")
