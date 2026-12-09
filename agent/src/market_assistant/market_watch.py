"""MarketWatcher：行情独立唤醒（规格 v4 §22.2 / ORCH / AGT-007）。

无公告时，完成的分钟 bar、形态确认、入场区触及、支撑跌破、
定期审议照样驱动决策流。纪律：
- 只用 is_final 的完成 bar（ORCH-001）；
- wake_key 幂等去重，同一状态不重复唤醒/下单（ORCH-003/AGT-008）；
- 每 N 分钟定期审议，无实质变化记 NO_CHANGE，不为看过盘造文字（ORCH-002）；
- 风险唤醒优先于新买入（ORCH-008）。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Optional

from .db import utcnow

WAKE_REASONS = ("NEW_EVENT_VERSION", "SETUP_FORMED", "ENTRY_ZONE_TOUCHED",
    "VOLUME_DRYUP",
                "SUPPORT_BROKEN", "VOLUME_ANOMALY", "POSITION_RISK",
                "ORDER_EXPIRING", "PERIODIC_REVIEW", "NO_CHANGE",
                # v87 扩展（拍板允许新增唤醒源）：消息×候选碰撞 / 用户直接提问
                "EVENT_CANDIDATE_HIT", "USER_QUERY")


@dataclass
class WakeEvent:
    symbol: str
    strategy_id: str
    wake_reason: str
    bar_ts: str
    wake_key: str
    detail: dict = field(default_factory=dict)


def _wake_key(symbol: str, strategy_id: str, reason: str,
              feature_hash: str, event_version: str = "") -> str:
    return f"{symbol}|{strategy_id}|{reason}|{feature_hash}|{event_version}"


class MarketWatcher:
    def __init__(self, conn: sqlite3.Connection, run_id: str):
        self.conn = conn
        self.run_id = run_id
        self._last_review_slot: Optional[str] = None

    def emit(self, ev: WakeEvent) -> Optional[str]:
        """幂等落库：同一 run+wake_key+bar_ts 只记一次。返回 wake_id 或 None（重复）。"""
        assert ev.wake_reason in WAKE_REASONS
        wid = str(uuid.uuid4())
        try:
            self.conn.execute(
                "INSERT INTO market_wake_event(wake_id, run_id, symbol, strategy_id,"
                " wake_key, wake_reason, bar_ts, detail, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (wid, self.run_id, ev.symbol, ev.strategy_id, ev.wake_key,
                 ev.wake_reason, ev.bar_ts, json.dumps(ev.detail, ensure_ascii=False),
                 utcnow()))
            self.conn.commit()
            return wid
        except sqlite3.IntegrityError:
            return None                    # 重复唤醒被抑制（AGT-008）

    def on_bar(self, symbol: str, strategy_id: str, bar_ts: str,
               *, entry_zone: Optional[tuple] = None,
               support: Optional[dict] = None,
               feature_hash: str = "") -> list[str]:
        """单根完成 bar 的唤醒检查。entry_zone=(lower, upper)；
        support={"price": p, "broken": bool}。返回实际落库的 wake_id 列表。"""
        out: list[str] = []
        if entry_zone is not None:
            key = _wake_key(symbol, strategy_id, "ENTRY_ZONE_TOUCHED", feature_hash)
            # 触及判定由调用方算好后传 bar low/high？简化：调用方只传 zone，
            # 这里记录 zone 激活状态；触及判定在 StrategyEngine 完成后来 emit。
            wid = self.emit(WakeEvent(symbol, strategy_id, "ENTRY_ZONE_TOUCHED",
                                      bar_ts, key, {"zone": list(entry_zone)}))
            if wid:
                out.append(wid)
        if support is not None and support.get("broken"):
            key = _wake_key(symbol, strategy_id, "SUPPORT_BROKEN",
                            feature_hash, str(support.get("version", "")))
            wid = self.emit(WakeEvent(symbol, strategy_id, "SUPPORT_BROKEN",
                                      bar_ts, key, {"support": support}))
            if wid:
                out.append(wid)
        return out

    def periodic_review(self, virtual_now: str, interval_minutes: int = 5,
                        material_changes: Optional[list[WakeEvent]] = None) -> Optional[str]:
        """定期审议（AGT-007/ORCH-002）：有实质变化返回唤醒，否则 NO_CHANGE。"""
        slot = virtual_now[:16]
        hh, mm = int(slot[11:13]), int(slot[14:16])
        if (hh * 60 + mm) % interval_minutes != 0:
            return None
        if slot == self._last_review_slot:
            return None
        self._last_review_slot = slot
        if material_changes:
            for ev in material_changes:
                self.emit(ev)
            return "material"
        key = _wake_key("ALL", "watcher", "PERIODIC_REVIEW", slot)
        return self.emit(WakeEvent("ALL", "watcher", "NO_CHANGE", slot, key,
                                   {"slot": slot}))
