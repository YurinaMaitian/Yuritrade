"""回放驱动：虚拟日内流程接线（规格 v2 §20 / RPL-014 / TIME-005）。

复用 P1 撮合引擎与 P3 推进循环，只注入 Clock/Gateway/延迟模型：
  session_open(virtual 09:00) → 当日可见事件(gateway) → 信号 →
  限价单(decision_ts = 虚拟时间 + 版本化分析延迟) → 当日 bar(gateway) →
  收盘独立对账(不一致 → 阻断 + 审计) → advance_session(下一开市日)。

市场不因回放暂停；分析延迟为固定版本化模型（默认 v1）。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable, Optional

from .broker.engine import Bar, BrokerEngine
from .clock import DualClock
from .pipeline import ForwardLoop
from .replay_gateway import ReplayGateway


@dataclass(frozen=True)
class AnalysisDelayModel:
    """TIME-005：版本化固定分析延迟模型。同版本内完全确定。"""

    version: str = "v1"
    delay_seconds: int = 30        # 结构化分析（便宜模型）默认 30s

    def decision_ts(self, event_visible_ts: str, clock: DualClock) -> str:
        """事件可见后第 delay 秒才可作为决策时间（用虚拟时钟推进后取时）。"""
        from datetime import datetime, timedelta
        base = datetime.fromisoformat(event_visible_ts.replace("Z", "+00:00"))
        return (base + timedelta(seconds=self.delay_seconds)).isoformat()


class ReplayBlocked(Exception):
    """回放流程阻断（对账失败/日历越界/未来数据泄漏）。"""


def run_session(
    conn: sqlite3.Connection,
    gateway: ReplayGateway,
    clock: DualClock,
    engine: BrokerEngine,
    loop: ForwardLoop,
    session_date: str,
    bars: list[Bar],
    prices: dict[str, Decimal],
    delay: AnalysisDelayModel = AnalysisDelayModel(),
    next_session: Optional[str] = None,
    analyzer: Optional[object] = None,
    history_closes: Optional[dict] = None,      # symbol -> 截至昨日的收盘序列（MA20 预热）
    apply_technical_exit: bool = False,          # technical_baseline_v1：跌破 MA20 退出
    chase_pct: "Decimal" = None,                 # 信号单追价比例（默认读配置口径 0.2%）
) -> dict:
    if chase_pct is None:
        from decimal import Decimal as _D
        chase_pct = _D("0.002")
    """单个虚拟交易日的完整闭环。返回收盘对账结果。

    RPL-014：收盘对账不一致 → ReplayBlocked + 审计，流程不得继续。
    时间推进：开盘(09:00 虚拟) → 收盘(15:00 虚拟) → 下一开市日开盘。
    """
    # 1. 虚拟开盘
    clock.advance_to(f"{session_date}T09:00:00+08:00")
    # 2. 当日可见文档/事件（gateway 已按 as_of 过滤未来数据）
    # 按 visible_at 归属交易日：盘后/非交易日公告在下一开市日 09:00 才可见（TIME-004）。
    # visible_at 为 NULL（旧数据）时回退按发布日归属，防 NULL 被 LIKE 静默过滤。
    visible_docs = gateway.documents(
        "(visible_at LIKE ?) OR (visible_at IS NULL AND published_at LIKE ?)",
        (f"{session_date}%", f"{session_date}%"))
    # 3. 信号→订单：decision_ts 必须 > 事件可见时间 + 延迟（引擎 PT-001 锚定）
    analyzed = 0
    for d in visible_docs:
        dt = delay.decision_ts(d["visible_at"] or d["published_at"], clock)
        d["_decision_ts"] = dt
        if analyzer is not None:
            from .replay_analysis import analyze_document
            sid = analyze_document(conn, d, analyzer, loop.cfg)
            d["_signal_id"] = sid
            if sid:
                analyzed += 1
    # 3b. 信号 → 保守订单（参考价=当日首 bar 开盘价；decision_ts 已含分析延迟）
    ref_price = bars[0].open if bars else None
    orders = 0
    for d in visible_docs:
        sid = d.get("_signal_id")
        if sid and ref_price is not None:
            cid = loop.on_signal(sid, session_date, ref_price,
                                 decision_ts=d["_decision_ts"], chase_pct=chase_pct)
            if cid:
                orders += 1
    # 3c. 技术基线退出（消息负责买，technical_baseline_v1 负责卖）。
    # 决策只用截至昨日的收盘（无前视），挂单价=当日开盘价，当日 bar 撮合。
    tech_exits = 0
    if apply_technical_exit and history_closes:
        from .technical import technical_exit_signal
        today_open = bars[0].open if bars else None
        for sym, hist in history_closes.items():
            if engine.account.lots.total_qty(sym) <= 0 or today_open is None:
                continue
            tsid = technical_exit_signal(conn, sym, list(hist))
            if tsid:
                loop.on_signal(tsid, session_date, today_open,
                               decision_ts=clock.virtual_now())
                tech_exits += 1
    # 4. 当日 bar 喂给撮合引擎（gateway 已剔除未来 bar）
    for b in bars:
        engine.on_bar(b, session_date)
    # 5. 收盘推进 + 独立对账（阻断即失败）
    clock.advance_to(f"{session_date}T15:00:00+08:00")
    try:
        rec = loop.end_of_day(session_date, prices)
    except ArithmeticError as exc:
        # end_of_day 自身对账失败也是阻断（统一转换为 ReplayBlocked + 审计）
        from .db import audit
        audit(conn, "replay_eod_blocked", actor="replay_driver",
              detail={"session": session_date, "run": gateway.run_id, "cause": str(exc)})
        raise ReplayBlocked(f"RPL-014：回放收盘对账失败（{session_date}），流程阻断") from exc
    if not rec["cash_ok"]:
        from .db import audit
        audit(conn, "replay_eod_blocked", actor="replay_driver",
              detail={"session": session_date, "run": gateway.run_id})
        raise ReplayBlocked(f"RPL-014：回放收盘对账失败（{session_date}），流程阻断")
    # 6. 推进到下一开市日（无记录 fail-closed；不得 date+1）
    if next_session is not None:
        clock.advance_session(next_session)
    return {"session": session_date, "nav": rec["nav"], "docs_seen": len(visible_docs),
            "signals": analyzed, "orders": orders, "tech_exits": tech_exits,
            "delay_version": delay.version}
