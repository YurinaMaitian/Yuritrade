"""议题跟踪（长期性决策的载体）：锁定热议面，跨平台持续取证。

英伟达式风波的标准生命周期：
    发酵中(active) → 市场已反应(reacted) → 官方证实(confirmed)
    / 官方证伪(denied) → 冷却(resolved)

- 议题挂实体词库（中英文/人名/别名），run_topic 驱动 social_search
  三平台轮询，新命中进 discovery_item（unverified，SRC-001）
- 量价异动由既有 RUM-002 通道记录 market_reaction（价/量/价+量），
  本模块据此升级议题状态——"A股午盘莫名拉升"这种**无文本信号**正是
  靠这条通道捕获：价格异动本身即触发，不依赖任何关键词命中
- 状态机留痕审计；confirmed/denied 必须挂官方 event_version 才允许
  翻转（event_versions.apply_version 是唯一能改事实状态的地方）
- 偏"赌"的决策出口：议题不直接交易——它喂 nightly 深研/盘前计划，
  由候选→EntryPlan→风控的正常路径决定（candidate_list != order_list）
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Optional

# 状态机（§5.6.3 rumor 生命周期扩展）
STATUSES = ("active", "reacted", "confirmed", "denied", "resolved")
# 允许的状态迁移：市场反应可反复（reacted→active 冷却后再异动）
_TRANSITIONS = {
    "active": {"reacted", "confirmed", "denied", "resolved"},
    "reacted": {"active", "confirmed", "denied", "resolved"},
    "confirmed": {"resolved"},
    "denied": {"resolved"},
    "resolved": {"active"},          # 同议题二次发酵（新版本链）
}


class TopicError(ValueError):
    pass


@dataclass
class TopicWatch:
    topic_id: str
    title: str
    terms: list[str]                 # 实体词（中/英/人名/别名）
    related_symbols: list[str]       # 关联标的（量价异动监听对象）
    status: str = "active"
    priority: str = "p2"             # 升 p1 由市场反应触发


def create_topic(conn: sqlite3.Connection, title: str, terms: list[str],
                 related_symbols: list[str] = ()) -> str:
    tid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO topic_watch(topic_id, title, terms_json, related_symbols_json,"
        " status, priority, created_at) VALUES (?,?,?,?,?,?,?)",
        (tid, title, json.dumps(terms, ensure_ascii=False),
         json.dumps(list(related_symbols), ensure_ascii=False),
         "active", "p2", _now()))
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), "topic_watch", "topic_created",
         json.dumps({"topic_id": tid, "title": title, "terms": terms},
                    ensure_ascii=False)))
    conn.commit()
    return tid


def get_topic(conn: sqlite3.Connection, topic_id: str) -> TopicWatch:
    r = conn.execute("SELECT * FROM topic_watch WHERE topic_id=?",
                     (topic_id,)).fetchone()
    if r is None:
        raise KeyError(topic_id)
    return TopicWatch(
        topic_id=r["topic_id"], title=r["title"],
        terms=json.loads(r["terms_json"]),
        related_symbols=json.loads(r["related_symbols_json"]),
        status=r["status"], priority=r["priority"])


def transition(conn: sqlite3.Connection, topic_id: str, new_status: str,
               reason: str, evidence_event_id: Optional[str] = None) -> None:
    """状态迁移。confirmed/denied 必须提供官方事件版本 ID——
    文本热度永远不能证实传闻（RUM-006 纪律）。"""
    t = get_topic(conn, topic_id)
    if new_status not in STATUSES:
        raise TopicError(f"未知状态: {new_status}")
    if new_status not in _TRANSITIONS[t.status]:
        raise TopicError(f"非法迁移 {t.status}→{new_status}")
    if new_status in ("confirmed", "denied") and not evidence_event_id:
        raise TopicError("confirmed/denied 必须挂官方 event_version（RUM-006）")
    conn.execute("UPDATE topic_watch SET status=?, priority=?"
                 " WHERE topic_id=?",
                 (new_status, "p1" if new_status == "reacted" else t.priority,
                  topic_id))
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?,?,?,?)",
        (_now(), "topic_watch", f"topic_{t.status}_to_{new_status}",
         json.dumps({"topic_id": topic_id, "reason": reason,
                     "evidence_event_id": evidence_event_id},
                    ensure_ascii=False)))
    conn.commit()


def run_topic(conn: sqlite3.Connection, topic_id: str,
              fetch=None) -> dict:
    """驱动一轮议题轮询：全词 × 全平台。返回各平台 {new, seen, error}。"""
    from .social_search import run_entity_search
    t = get_topic(conn, topic_id)
    return run_entity_search(conn, t.terms, fetch=fetch)


def active_topics(conn: sqlite3.Connection) -> list[TopicWatch]:
    rows = conn.execute(
        "SELECT * FROM topic_watch WHERE status IN ('active','reacted')"
        " ORDER BY priority DESC, created_at").fetchall()
    return [TopicWatch(topic_id=r["topic_id"], title=r["title"],
                       terms=json.loads(r["terms_json"]),
                       related_symbols=json.loads(r["related_symbols_json"]),
                       status=r["status"], priority=r["priority"])
            for r in rows]


def _now() -> str:
    from .db import utcnow
    return utcnow()
