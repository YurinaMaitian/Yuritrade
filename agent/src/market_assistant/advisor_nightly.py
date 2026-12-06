"""Advisor composer ↔ nightly 管线接线（投顾方案 Week 4，meta-strategy 轨道）。

接线点：每晚确定性初筛候选 →（若有缠论候选标注）composer 分档 →
  1. 全量落 advisor_tiering（不可变快照，shadow 标记）
  2. "推荐"档优先注入深研队列（queue_deep_research 前置插 priority）
  3. 产出盘前计划输入（§6.2：composer 止于候选分档，不直接出推荐）

Shadow 纪律（§8.8）：meta_strategy.enabled=false 期间一切 tiering
shadow=1，不参与任何实盘/paper 决策，只积累对照数据；启用需显式
配置翻转 + 预注册指标对照（§7.2）。
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Optional

SHADOW_ENV = "MA_ADVISOR_SHADOW"


@dataclass
class NightlyResult:
    tiering_id: str
    tier: str
    recommended: list = field(default_factory=list)
    shadow: bool = True


def shadow_enabled() -> bool:
    """默认 true（meta-strategy 默认关闭=影子期）。显式设
    MA_ADVISOR_SHADOW=0 且 meta 审批通过后才可能非影子。"""
    return os.environ.get(SHADOW_ENV, "1") != "0"


def run_advisor_night(conn: sqlite3.Connection, night_id: str,
                      chan_candidates: list[dict],
                      policy_events: Optional[dict] = None,
                      capital_ctxs: Optional[dict] = None,
                      nightly_screen: Optional[list] = None) -> list[NightlyResult]:
    """每晚一批：缠论候选过 composer，落库+推荐档前置。

    nightly_screen：确定性初筛候选（无缠论标注的）——全部观察档入档，
    不走 composer（诚实标注"未经结构层评估"）。
    """
    from .composer import adjudicate_batch
    shadow = shadow_enabled()
    results: list[NightlyResult] = []
    adjudicated = adjudicate_batch(conn, chan_candidates or [],
                                   policy_events, capital_ctxs)
    for cand, adj in adjudicated:
        tid = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO advisor_tiering(tiering_id, night_id, candidate_json,"
            " tier, reason, policy_action, shadow, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (tid, night_id, json.dumps(cand, ensure_ascii=False), adj.tier,
             adj.reason, adj.policy_action, 1 if shadow else 0, _now()))
        results.append(NightlyResult(tiering_id=tid, tier=adj.tier,
                                       shadow=shadow))
    for sym in (nightly_screen or []):
        tid = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO advisor_tiering(tiering_id, night_id, candidate_json,"
            " tier, reason, policy_action, shadow, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (tid, night_id,
             json.dumps({"symbol": sym, "source": "nightly_screen"},
                        ensure_ascii=False),
             "观察", "确定性初筛候选，未经结构层评估", "none",
             1 if shadow else 0, _now()))
        results.append(NightlyResult(tiering_id=tid, tier="观察", shadow=shadow))
    conn.commit()
    return results


def recommended_symbols(conn: sqlite3.Connection, night_id: str) -> list[str]:
    """推荐档清单（深研队列前置输入；影子期仅供对照，不触发任何订单）。"""
    rows = conn.execute(
        "SELECT candidate_json FROM advisor_tiering WHERE night_id=?"
        " AND tier='推荐' ORDER BY created_at", (night_id,)).fetchall()
    out = []
    for r in rows:
        try:
            out.append(json.loads(r["candidate_json"])["symbol"])
        except Exception:
            continue
    return out


def _now() -> str:
    from .db import utcnow
    return utcnow()
