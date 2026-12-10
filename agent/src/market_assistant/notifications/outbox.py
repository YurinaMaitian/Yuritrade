"""通知 outbox 与 dispatcher。"""

from __future__ import annotations

import os

import sqlite3
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

from ..db import utcnow

ChannelSender = Callable[[str, str], bool]   # (title, body) -> success


# 推送开关（开发期全量观察 ↔ 生产期因子过滤）：
#   MA_PUSH_MODE=all      所有 p2/p3 消息都入 outbox（观察处理质量）
#   MA_PUSH_MODE=filtered 默认；p2/p3 被过滤，只留值得推的（§14.1 后期由
#                         §5.4 关注分+关键词决定"值得推"，本开关只是总闸）
_PUSH_MODE = os.environ.get("MA_PUSH_MODE", "filtered")


def push_enabled(priority: str) -> bool:
    if _PUSH_MODE == "all":
        return True
    return priority in ("p0", "p1")


def enqueue(conn: sqlite3.Connection, channel: str, title: str, body: str,
            dedup_key: str, priority: str = "p2") -> Optional[str]:
    """入队；dedup_key 冲突时返回 None（不重复推送）。

    v67：推送总闸（push_enabled/MA_PUSH_MODE）不再拦截入库——notification 是
    面板与工作台的数据源，可见性必须与投递策略解耦；p2/p3 投递取舍归派发侧
    （拦入库曾致 2026-12-07 简报生成但面板空白实案）。当前仅简报走 p2。
    """
    # v172：长正文切段——QQ 单条有长度上限，超长消息发送端必失败（复盘包 qq:ops
    # 5 连 failed 实案的嫌疑犯之一）。>1400 字符拆多条，dedup_key 加 #pN，面板按条渲染
    if body and len(body) > 1400:
        parts = [body[i:i + 1400] for i in range(0, len(body), 1400)]
        first_id = None
        for idx, part in enumerate(parts):
            nid = enqueue(conn, channel,
                          title if idx == 0 else f"{title}（{idx + 1}/{len(parts)}）",
                          part, f"{dedup_key}#p{idx}", priority)
            if idx == 0:
                first_id = nid
        return first_id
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
            if sender is None:
                # v168：沉默断链可见化——sender 未注册（channel 写错/名册缺员）记审计，
                # 每小时每通道至多一条（防退避刷屏）；§14.2 冻结语义不变
                _alarmed = self.conn.execute(
                    "SELECT 1 FROM audit_log WHERE action='channel_unrouted'"
                    " AND detail_json LIKE ? AND at >= datetime('now','-1 hours')",
                    (f'%"{r["channel"]}"%',)).fetchone()
                if not _alarmed:
                    from ..db import audit as _audit
                    _audit(self.conn, "channel_unrouted", actor="dispatcher",
                           detail={"channel": r["channel"],
                                   "notif_id": r["notif_id"],
                                   "note": "sender 名册无此通道，冻结退避中；查 channel 拼写或补 OPENID"})
                # §14.2/OPS-002：通道未接入（如 qq 尚未 attach）时冻结 pending，
                # 不得标 failed——QQ 恢复后按优先级重试，不丢消息。
                backoff = self.RETRY_BASE_SECONDS * (2 ** min(r["attempts"], 6))
                self.conn.execute(
                    "UPDATE notification SET attempts=attempts+1,"
                    " next_retry_at=datetime(?, '+{0} seconds')"
                    " WHERE notif_id=?".format(backoff), (now, r["notif_id"]))
                self.conn.commit()
                deferred += 1
                continue
            ok = False
            try:
                ok = bool(sender(r["title"], r["body"]))
            except Exception as _e:
                # v172：发送失败可见化——异常落 last_error（幂等 ALTER）+ 审计；
                # 此前静默吞掉，qq:ops 12 连 failed 永远查不到原因
                _err = repr(_e)[:200]
                try:
                    conn.execute("ALTER TABLE notification ADD COLUMN last_error TEXT")
                except sqlite3.Error:
                    pass
                conn.execute("UPDATE notification SET last_error=? WHERE notif_id=?",
                             (_err, r["notif_id"]))
                from ..db import audit as _audit2
                _audit2(conn, "notification_send_failed", actor="dispatcher",
                        detail={"notif_id": r["notif_id"], "channel": r["channel"],
                                "error": _err})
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
