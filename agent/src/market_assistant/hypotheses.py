"""经验假设注册表（规格 v5 §8.3）：假设不是规则，阈值是研究配置。

任何"N 日内 ≥M 条同向事件"类的魔数必须先进这里（status=proposed），
经样本外验证+人工审批才能 active；active 之前策略代码不得引用其
阈值。golden set 等 in-sample 结果一律 in_sample=1 不作有效性声明。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Optional

STATUSES = ("proposed", "testing", "active", "disabled")


class HypothesisError(ValueError):
    pass


def register_hypothesis(conn: sqlite3.Connection, title: str, scope: str,
                      event_type: str, conditions: dict, feature_definitions: dict,
                      label_definition: dict, lookback_window: str,
                      validation_window: str,
                      transaction_cost_assumption: str = "research_default_v1",
                      source_note: str = "", owner: str = "system",
                      hypothesis_id: str = "") -> str:
    if not conditions or not feature_definitions or not label_definition:
        raise HypothesisError("conditions/feature_definitions/label_definition 必填（§8.3）")
    hid = hypothesis_id or f"H-{uuid.uuid4().hex[:8]}"
    conn.execute(
        "INSERT INTO market_hypothesis(hypothesis_id, title, scope, event_type,"
        " conditions_json, feature_definitions_json, label_definition_json,"
        " lookback_window, validation_window, transaction_cost_assumption,"
        " status, source_note, owner, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (hid, title, scope, event_type,
         json.dumps(conditions, ensure_ascii=False),
         json.dumps(feature_definitions, ensure_ascii=False),
         json.dumps(label_definition, ensure_ascii=False),
         lookback_window, validation_window, transaction_cost_assumption,
         "proposed", source_note, owner, _now()))
    conn.commit()
    return hid


def set_status(conn: sqlite3.Connection, hypothesis_id: str, status: str,
               actor: str = "system") -> None:
    """状态机：proposed→testing→active→disabled（active 需人工审批记录）。"""
    if status not in STATUSES:
        raise HypothesisError(f"status ∈ {STATUSES}")
    row = conn.execute("SELECT status FROM market_hypothesis WHERE hypothesis_id=?",
                       (hypothesis_id,)).fetchone()
    if row is None:
        raise KeyError(hypothesis_id)
    order = {s: i for i, s in enumerate(STATUSES)}
    step = order[status] - order[row["status"]]
    if status == "disabled":
        pass                                # 任意状态可停用
    elif step != 1:
        raise HypothesisError(
            f"状态机必须逐步：{row['status']}→{status} "
            f"{'（回退）' if step < 0 else '（跳级）'}不允许，"
            f"active 需经 testing+样本外验证+人工审批")
    conn.execute(
        "UPDATE market_hypothesis SET status=?, last_validated_at=?,"
        " version=version+1 WHERE hypothesis_id=?",
        (status, _now(), hypothesis_id))
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), actor, "hypothesis_status_changed",
         json.dumps({"hypothesis_id": hypothesis_id,
                     "from": row["status"], "to": status}, ensure_ascii=False)))
    conn.commit()


def record_validation(conn: sqlite3.Connection, hypothesis_id: str,
                      dataset_id: str, result: dict,
                      in_sample: bool = False) -> str:
    vid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO hypothesis_validation(validation_id, hypothesis_id,"
        " dataset_id, result_json, in_sample, created_at) VALUES (?,?,?,?,?,?)",
        (vid, hypothesis_id, dataset_id,
         json.dumps(result, ensure_ascii=False), 1 if in_sample else 0, _now()))
    conn.commit()
    return vid


def active_threshold(conn: sqlite3.Connection, hypothesis_id: str) -> Optional[dict]:
    """策略代码唯一合法入口：只有 status=active 才返回阈值配置。"""
    row = conn.execute(
        "SELECT conditions_json FROM market_hypothesis WHERE hypothesis_id=?"
        " AND status='active' AND (valid_to IS NULL OR valid_to >= ?)",
        (hypothesis_id, _now()[:10])).fetchone()
    return json.loads(row["conditions_json"]) if row else None


def _now() -> str:
    from .db import utcnow
    return utcnow()


# ---- 种子假设：三层融合方案的 policy_density（H-POL-DENSITY-001） ----

POLICY_DENSITY_ID = "H-POL-DENSITY-001"

def seed_policy_density(conn: sqlite3.Connection) -> str:
    """投顾三层融合方案 v0.2 §4.3 的"20 日内 ≥3 条同向 L2 政策事件"
    触发小转大升档——按 §8.3 注册为假设（proposed），非规则。"""
    return register_hypothesis(
        conn,
        title="政策密度预警：20 日内 ≥3 条同向 L2 政策事件预示情绪底",
        scope="全市场",
        event_type="policy",
        conditions={"window_days": 20, "min_same_direction_l2": 3,
                    "direction": "market_supportive",
                    "uplift_ceiling": "回避→观察",
                    "applies_to": "xiaozhuanda 低点候选"},
        feature_definitions={"policy_density": "窗口内同向 L2 政策事件计数",
                             "l2_source_tier": "L2=0.6 信任权重"},
        label_definition={"label": "窗口后 20 日全 A 等权涨幅 > 2%",
                          "regime_control": "剔除单边下跌段（§6.3 H-POL-001 控制变量）"},
        lookback_window="2024-01~2026-11 全量政策事件回放",
        validation_window="2026-12 起前向 shadow（双臂，预注册指标 §7.2）",
        source_note="投顾三层融合方案 v0.2 §4.3；阈值初值待 shadow 校准",
        owner="advisor-composer",
        hypothesis_id=POLICY_DENSITY_ID)
