"""盘前/盘中/盘后复盘与用户意见（规格 v4 §15）。

四类记录分开保存，不可覆盖：
- premarket_plan   盘前关注、触发条件和无效条件
- intraday_decision 当时信号、输入和订单（inputs_json 为不可变快照）
- postmarket_review 实际结果、错误、反证和次日计划（七要素见 spec）
- user_note        用户观点 / social_opinion（第三方解读，默认未核实）

每晚复盘包 = §15 要求的 7 项内容，可导出 Markdown 供网页版 Kimi 人工讨论；
讨论结果作为新复盘版本导入，原始决策不得被覆盖（事后知道的结果不得写回
当时判断）。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Optional

REVIEW_PACKAGE_SECTIONS = (
    "plan_vs_actual", "fills_and_fees", "account_compare", "event_followup",
    "infra_issues", "user_deviation", "user_opinions",
)


def _now() -> str:
    from .db import utcnow
    return utcnow()


def save_premarket_plan(conn: sqlite3.Connection, plan_date: str,
                        focus_symbols: list[str],
                        trigger_conditions: list[dict],
                        invalid_conditions: list[dict],
                        plan_note: str = "") -> str:
    pid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO premarket_plan(plan_id, plan_date, focus_symbols,"
        " trigger_conditions, invalid_conditions, plan_note, created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (pid, plan_date, json.dumps(focus_symbols, ensure_ascii=False),
         json.dumps(trigger_conditions, ensure_ascii=False),
         json.dumps(invalid_conditions, ensure_ascii=False),
         plan_note, _now()))
    conn.commit()
    return pid


def save_intraday_decision(conn: sqlite3.Connection, plan_date: str, symbol: str,
                           action: str, inputs: dict,
                           signal_id: Optional[str] = None,
                           order_id: Optional[str] = None) -> str:
    if action not in ("observe", "buy", "sell", "hold"):
        raise ValueError(f"未知盘中动作: {action}")
    did = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO intraday_decision(decision_id, plan_date, symbol, signal_id,"
        " inputs_json, action, order_id, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (did, plan_date, symbol, signal_id,
         json.dumps(inputs, ensure_ascii=False, sort_keys=True),
         action, order_id, _now()))
    conn.commit()
    return did


def save_postmarket_review(conn: sqlite3.Connection, plan_date: str,
                         plan_vs_actual: list[dict],
                         fills: list[dict],
                         account_compare: Optional[dict] = None,
                         event_followup: Optional[list] = None,
                         infra_issues: Optional[list] = None,
                         user_deviation: Optional[list] = None,
                         next_day_plan: str = "") -> str:
    rid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO postmarket_review(review_id, plan_date, plan_vs_actual_json,"
        " fills_json, account_compare_json, event_followup_json, infra_issues_json,"
        " user_deviation_json, next_day_plan, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (rid, plan_date, json.dumps(plan_vs_actual, ensure_ascii=False),
         json.dumps(fills, ensure_ascii=False),
         json.dumps(account_compare, ensure_ascii=False),
         json.dumps(event_followup or [], ensure_ascii=False),
         json.dumps(infra_issues or [], ensure_ascii=False),
         json.dumps(user_deviation or [], ensure_ascii=False),
         next_day_plan, _now()))
    conn.commit()
    return rid


def save_user_note(conn: sqlite3.Connection, plan_date: str, content: str,
                   source: str = "user") -> str:
    if source not in ("user", "social_opinion"):
        raise ValueError(f"user_note source 只能是 user/social_opinion: {source}")
    nid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO user_note(note_id, plan_date, content, source, created_at)"
        " VALUES (?,?,?,?,?)",
        (nid, plan_date, content, source, _now()))
    conn.commit()
    return nid


def export_review_package(conn: sqlite3.Connection, plan_date: str) -> str:
    """§15 复盘包导出 Markdown。缺项显式标注（不编造），事后结论不写入当时判断。"""
    plan = conn.execute(
        "SELECT * FROM premarket_plan WHERE plan_date = ? ORDER BY created_at",
        (plan_date,)).fetchall()
    decisions = conn.execute(
        "SELECT * FROM intraday_decision WHERE plan_date = ? ORDER BY created_at",
        (plan_date,)).fetchall()
    review = conn.execute(
        "SELECT * FROM postmarket_review WHERE plan_date = ? ORDER BY created_at DESC",
        (plan_date,)).fetchone()
    notes = conn.execute(
        "SELECT * FROM user_note WHERE plan_date = ? ORDER BY created_at",
        (plan_date,)).fetchall()

    L: list[str] = [f"# 复盘包 {plan_date}", ""]
    L.append("## 1. 盘前计划与实际信号的差异")
    if review:
        L.append("```json"); L.append(review["plan_vs_actual_json"]); L.append("```")
    else:
        L.append("_（缺：postmarket_review.plan_vs_actual）_")
    L.append("")
    L.append("## 2. 成交、未成交、风控拒绝和费用")
    if review:
        L.append("```json"); L.append(review["fills_json"]); L.append("```")
    else:
        L.append("_（缺：postmarket_review.fills_json）_")
    L.append("")
    L.append("## 3. 基准、技术-only 和消息账户对照")
    L.append(("```json\n" + review["account_compare_json"] + "\n```")
             if review and review["account_compare_json"] not in (None, "null")
             else "_（缺：未运行对照账户）_")
    L.append("")
    L.append("## 4. 政策、财报和公司事件的后续进展")
    L.append(("```json\n" + review["event_followup_json"] + "\n```")
             if review and review["event_followup_json"] not in (None, "[]")
             else "_（缺：event_followup）_")
    L.append("")
    L.append("## 5. 采集延迟、重复聚类、实体错误和模型成本")
    L.append(("```json\n" + review["infra_issues_json"] + "\n```")
             if review and review["infra_issues_json"] not in (None, "[]")
             else "_（缺：infra_issues）_")
    L.append("")
    L.append("## 6. 真实成交与系统建议的偏离")
    L.append(("```json\n" + review["user_deviation_json"] + "\n```")
             if review and review["user_deviation_json"] not in (None, "[]")
             else "_（缺：user_deviation）_")
    L.append("")
    L.append("## 7. 用户意见和需要次日验证的问题")
    if notes:
        for nt in notes:
            tag = "用户" if nt["source"] == "user" else "第三方解读(未核实)"
            L.append(f"- [{tag}] {nt['content']}")
    else:
        L.append("_（缺：user_note）_")
    L.append("")
    if review and review["next_day_plan"]:
        L.append("## 次日计划"); L.append(review["next_day_plan"]); L.append("")
    if plan:
        L.append(f"_盘前计划 {len(plan)} 条；盘中决策 {len(decisions)} 条_")
    return "\n".join(L)
