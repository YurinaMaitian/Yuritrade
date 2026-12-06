"""买前论点与建议有效期（规格 v5 §22.9-22.10）。

- ex_ante_thesis：买入审议前由确定性代码创建，不可变。Trader 只能
  引用证据和解释，不能修改数值计划。hypothetical_view 必须回答：
  "假设已按拟议仓位持有，是否仍接受同一逻辑/失效/最大风险？"（§22.9）
- decision_validity：每条建议的 as_of/quote_ts/事件版本/持仓版本/
  valid_until + 状态机。新重大事件使其 SUPERSEDED/NEEDS_RECONFIRM，
  不得暗中改写旧建议（§22.10）。
- 推送前复核 pre_send_recheck：重读最新事件版本/行情时间/计划状态，
  实质变化 → 旧建议失效并返回需重建。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Optional


class ThesisError(ValueError):
    pass


VALIDITY_STATUSES = ("ACTIVE", "NEEDS_RECONFIRM", "SUPERSEDED", "EXPIRED",
                     "STALE_DATA")


def create_thesis(conn: sqlite3.Connection, decision_id: str, symbol: str,
                  playbook_id: str, entry_plan_id: str, as_of: str,
                  thesis_statement: str, why_now: str,
                  supporting: list[str], counter: list[str],
                  invalidation: list[dict], hypothetical_view: str,
                  position_revision: str, config_hash: str = "v1") -> str:
    """创建不可变买前论点。hypothetical_view 为空 → 拒绝（DEC-001/002）。"""
    if not thesis_statement.strip() or not why_now.strip():
        raise ThesisError("论点与 why_now 必填（DEC-001）")
    if not invalidation:
        raise ThesisError("至少一条失效条件（DEC-001）")
    if not hypothetical_view.strip():
        raise ThesisError("假设持仓审查必填：'假设已持有是否仍接受'（DEC-002）")
    tid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO ex_ante_thesis(thesis_id, decision_id, symbol, playbook_id,"
        " entry_plan_id, as_of, thesis_statement, why_now, supporting_json,"
        " counter_json, invalidation_json, hypothetical_view, position_revision,"
        " config_hash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tid, decision_id, symbol, playbook_id, entry_plan_id, as_of,
         thesis_statement, why_now, json.dumps(supporting, ensure_ascii=False),
         json.dumps(counter, ensure_ascii=False),
         json.dumps(invalidation, ensure_ascii=False),
         hypothetical_view, position_revision, config_hash, _now()))
    conn.commit()
    return tid


@dataclass
class ValidityCheck:
    ok: bool                       # 可推送/可执行
    status: str                    # ACTIVE / NEEDS_RECONFIRM / SUPERSEDED / EXPIRED / STALE_DATA
    reason: Optional[str] = None


def create_validity(conn: sqlite3.Connection, decision_id: str, as_of: str,
                    quote_ts: str, event_versions: list[str],
                    position_revision: str, valid_until: str) -> None:
    if not all([decision_id, as_of, quote_ts, position_revision, valid_until]):
        raise ThesisError("decision_id/as_of/quote_ts/position_revision/valid_until 必填（DEC-009）")
    conn.execute(
        "INSERT INTO decision_validity(decision_id, as_of, quote_ts,"
        " event_versions, position_revision, valid_until, status, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (decision_id, as_of, quote_ts,
         json.dumps(event_versions, ensure_ascii=False),
         position_revision, valid_until, "ACTIVE", _now()))
    conn.commit()


def pre_send_recheck(conn: sqlite3.Connection, decision_id: str,
                     latest_event_ts: Optional[str] = None,
                     latest_quote_ts: Optional[str] = None,
                     plan_status: Optional[str] = None) -> ValidityCheck:
    """推送前确定性复核（§22.10 步骤 4-5）。

    三个变化源任一新于建议 as_of → 失效：
    - 新事件版本（官方消息落地）
    - 行情刷新（quote_ts 更新）
    - 计划状态变化（EntryPlan 被撤销/成交）
    失效=创建新 decision 的前置，旧行只更新状态不复写内容。
    """
    row = conn.execute("SELECT * FROM decision_validity WHERE decision_id=?",
                       (decision_id,)).fetchone()
    if row is None:
        return ValidityCheck(False, "EXPIRED", "decision 不存在")
    if row["status"] != "ACTIVE":
        return ValidityCheck(False, row["status"], "非 ACTIVE 状态")
    now = _now()
    if now > row["valid_until"]:
        _set_status(conn, decision_id, "EXPIRED")
        return ValidityCheck(False, "EXPIRED", "超过 valid_until")
    if latest_event_ts and latest_event_ts > row["as_of"]:
        _set_status(conn, decision_id, "NEEDS_RECONFIRM")
        return ValidityCheck(False, "NEEDS_RECONFIRM", "出现晚于 as_of 的新事件版本")
    if latest_quote_ts and latest_quote_ts > row["quote_ts"]:
        _set_status(conn, decision_id, "STALE_DATA")
        return ValidityCheck(False, "STALE_DATA", "行情已刷新，quote 陈旧")
    if plan_status and plan_status != "active":
        _set_status(conn, decision_id, "SUPERSEDED")
        return ValidityCheck(False, "SUPERSEDED", f"计划状态 {plan_status}")
    conn.execute("UPDATE decision_validity SET rechecked_at=? WHERE decision_id=?",
                 (now, decision_id))
    conn.commit()
    return ValidityCheck(True, "ACTIVE")


def supersede(conn: sqlite3.Connection, old_decision_id: str,
              new_decision_id: str, reason: str) -> None:
    """新事件取代旧建议：旧行标 SUPERSEDED 且保留原样，新 decision 独立。"""
    conn.execute(
        "UPDATE decision_validity SET status='SUPERSEDED', superseded_by=?"
        " WHERE decision_id=?", (new_decision_id, old_decision_id))
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), "decision_validity", "decision_superseded",
         json.dumps({"old": old_decision_id, "new": new_decision_id,
                     "reason": reason}, ensure_ascii=False)))
    conn.commit()


def _set_status(conn, decision_id, status):
    conn.execute("UPDATE decision_validity SET status=? WHERE decision_id=?",
                 (status, decision_id))
    conn.commit()


def _now() -> str:
    from .db import utcnow
    return utcnow()
