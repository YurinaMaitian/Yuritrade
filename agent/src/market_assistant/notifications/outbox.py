"""通知 outbox 与 dispatcher。"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

from ..db import utcnow

ChannelSender = Callable[[str, str], bool]   # (title, body) -> success


def enqueue(conn: sqlite3.Connection, channel: str, title: str, body: str,
            dedup_key: str, priority: str = "p2") -> Optional[str]:
    """入队；dedup_key 冲突返回 None（重复提醒被合并，不重复推送）。"""
    try:
        notif_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO notification(notif_id, channel, title, body, dedup_key, priority,"
            " status, created_at) VALUES (?,?,?,?,?,?, 'pending', ?)",
            (notif_id, channel, title, body, dedup_key, priority, utcnow()))
        conn.commit()
        return notif_id
    except sqlite3.IntegrityError:
        return None


@dataclass
class DispatchResult:
    sent: int
    failed: int
    deferred: int


class Dispatcher:
    """按通道投递 outbox。指数退避：attempts 决定 next_retry_at（测试可注入 now）。"""

    RETRY_BASE_SECONDS = 30

    def __init__(self, conn: sqlite3.Connection,
                 senders: Optional[dict[str, ChannelSender]] = None):
        self.conn = conn
        self.senders = senders or {"web": lambda t, b: True}

    def dispatch_pending(self, now: Optional[str] = None) -> DispatchResult:
        now = now or utcnow()
        rows = self.conn.execute(
            "SELECT * FROM notification WHERE status = 'pending'"
            " AND (next_retry_at IS NULL OR next_retry_at <= ?) ORDER BY created_at",
            (now,)).fetchall()
        sent = failed = deferred = 0
        for r in rows:
            sender = self.senders.get(r["channel"])
            if sender is None:                       # 通道未接入（如 qq 延后）：冻结不重试
                self.conn.execute(
                    "UPDATE notification SET status='failed', attempts=attempts+1,"
                    " next_retry_at=NULL WHERE notif_id=?", (r["notif_id"],))
                self.conn.commit()
                failed += 1
                continue
            ok = False
            try:
                ok = bool(sender(r["title"], r["body"]))
            except Exception:
                ok = False
            if ok:
                self.conn.execute(
                    "UPDATE notification SET status='sent', sent_at=?, attempts=attempts+1"
                    " WHERE notif_id=?", (utcnow(), r["notif_id"]))
                self.conn.commit()
                sent += 1
            else:
                attempts = r["attempts"] + 1
                if attempts >= 5:
                    self.conn.execute(
                        "UPDATE notification SET status='failed', attempts=? WHERE notif_id=?",
                        (attempts, r["notif_id"]))
                else:
                    backoff = self.RETRY_BASE_SECONDS * (2 ** attempts)
                    self.conn.execute(
                        "UPDATE notification SET attempts=?, next_retry_at=datetime(?, '+{0} seconds')"
                        " WHERE notif_id=?".format(backoff),
                        (attempts, now, r["notif_id"]))
                    deferred += 1
                self.conn.commit()
                if attempts >= 5:
                    failed += 1
        return DispatchResult(sent=sent, failed=failed, deferred=deferred)


def list_recent(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        "SELECT notif_id, channel, title, priority, status, created_at, sent_at"
        " FROM notification ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
