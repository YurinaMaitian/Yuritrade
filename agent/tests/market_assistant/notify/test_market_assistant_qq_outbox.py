"""v13 QQ outbox 链路：§14.2 不丢消息 / P0 钩子 / sender 适配。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import src.market_assistant.db as ma_db
from src.market_assistant.notifications.outbox import Dispatcher, enqueue
from src.market_assistant.notifications.qq_sender import make_qq_sender
from src.market_assistant import event_versions as ev
from src.market_assistant import playbook_support_exit as sbe
from src.market_assistant.playbook_bigyang import DailyBar


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _seed_event(conn):
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256,"
                 " path, content_type, published_at, title, fetched_at, dedup_key)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?)",
                 ("d1", "s1", "http://x/1", "h1", "", "text/html",
                  "2026-12-04T09:00:00+08:00", "中标公告", ma_db.utcnow(), "k1"))
    conn.execute("INSERT INTO document_event(event_id, doc_id, symbol, event_type,"
                 " importance, half_life_minutes, title, published_at, created_at)"
                 " VALUES (?,?,?,?,?,?,?,?,?)",
                 ("ev-1", "d1", "600176.SH", "company_event", "high", 240,
                  "中标公告", "2026-12-04T09:00:00+08:00", ma_db.utcnow()))
    conn.execute("INSERT INTO signal(signal_id, event_id, doc_id, symbol, direction,"
                 " confidence, reasoning, model_env, status, created_at)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?)",
                 ("sig-1", "ev-1", "d1", "600176.SH", 1, 0.8, "t", "fixture",
                  "active", ma_db.utcnow()))
    conn.commit()


def test_dispatcher_freezes_when_sender_missing(tmp_path):
    """§14.2/OPS-002：通道未接入 → 消息保持 pending（冻结），不标 failed。"""
    c = _conn(tmp_path)
    enqueue(c, "qq", "标题", "正文", dedup_key="k1", priority="p0")
    d = Dispatcher(c)
    r = d.dispatch_pending()
    assert r.sent == 0 and r.failed == 0 and r.deferred == 1
    row = c.execute("SELECT status, attempts FROM notification WHERE dedup_key='k1'").fetchone()
    assert row["status"] == "pending" and row["attempts"] == 1


def test_dispatcher_sends_with_sender_and_dedup_merges(tmp_path):
    """sender 正常则投递；同 dedup_key 重复入队合并不重复轰炸。"""
    c = _conn(tmp_path)
    sent = []
    d = Dispatcher(c)
    d.senders["qq"] = lambda title, body: sent.append(title) or True
    enqueue(c, "qq", "T1", "b", dedup_key="k1", priority="p0")
    enqueue(c, "qq", "T1-更新", "b2", dedup_key="k1", priority="p0")
    r = d.dispatch_pending()
    assert r.sent == 1 and len(sent) == 1          # 合并为一条


def test_qq_sender_wraps_async_channel(tmp_path):
    """适配器把 async 通道方法包成同步 sender。"""
    calls = []
    class FakeQQ:
        async def send_text(self, chat_id, content):
            calls.append((chat_id, content))
    sender = make_qq_sender(FakeQQ(), "10001")
    assert sender("标题", "正文") is True
    assert calls == [("10001", "标题\n正文")]


def test_weaken_hook_enqueues_p0(tmp_path):
    """更正/撤回削弱原结论 → P0 通知入 outbox，且削弱主路径不依赖推送。"""
    c = _conn(tmp_path)
    _seed_event(c)
    n = ev.weaken_original(c, "ev-1", "correction: 金额更正")
    assert n == 1
    row = c.execute("SELECT * FROM notification WHERE priority='p0'").fetchone()
    assert row is not None and "削弱" in row["title"]
    assert "sig-1 已标记" in row["body"] or "weakened" in row["body"]


def test_support_break_hook_enqueues_p0(tmp_path):
    """支撑跌破 → P0 风险推送（conn 可选，纯函数默认无推送）。"""
    c = _conn(tmp_path)
    daily = []
    for i in range(20):
        mm, dd = divmod(i, 28)
        daily.append(DailyBar(date=f"2026-11-{i+1:02d}", open=Decimal("12.5"),
                              high=Decimal("12.6"), low=Decimal("12.4"),
                              close=Decimal("12.5"), volume=1000000))
    daily[-1] = DailyBar(date="2026-11-20", open=Decimal("11.2"), high=Decimal("11.3"),
                         low=Decimal("11.0"), close=Decimal("11.1"), volume=1000000)
    sig = sbe.check_daily_break(daily, Decimal("12.0"), "600176.SH", conn=c)
    assert sig is not None
    row = c.execute("SELECT * FROM notification WHERE priority='p0'").fetchone()
    assert row is not None and "支撑跌破" in row["title"]
