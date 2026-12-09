"""v60：盘中 5 分钟定期审议 + LLM 简报。"""
import sqlite3
from decimal import Decimal

import pytest

from src.market_assistant import live_review as lr_mod
from src.market_assistant.live_review import LiveReview


def _mkconn(tmp_path):
    c = sqlite3.connect(tmp_path / "lr.db")
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE official_document(id TEXT);
    CREATE TABLE document_event(id TEXT);
    CREATE TABLE discovery_item(id TEXT, adapter_id TEXT, route_id TEXT, title TEXT, retrieved_at TEXT);
    CREATE TABLE paper_order(id TEXT);
    CREATE TABLE paper_fill(id TEXT, symbol TEXT, side TEXT, quantity INTEGER, price TEXT);
    CREATE TABLE market_wake_event(wake_id TEXT, run_id TEXT, symbol TEXT, strategy_id TEXT,
        wake_key TEXT, wake_reason TEXT, bar_ts TEXT, detail TEXT, created_at TEXT);
    CREATE TABLE notification(notif_id TEXT PRIMARY KEY, channel TEXT, title TEXT, body TEXT,
        dedup_key TEXT UNIQUE, priority TEXT, status TEXT, created_at TEXT);
    CREATE TABLE audit_log(at TEXT, actor TEXT, action TEXT, detail_json TEXT);
    CREATE TABLE strategy_funnel_daily(day TEXT, symbol TEXT, strategy_id TEXT, stage TEXT, reason TEXT, count INTEGER, ref_id TEXT);
    """)
    return c


from src.market_assistant.llm.analyzer import LlmResult   # v66.1：用真实返回类型做 stub


def _R(**payload):
    return LlmResult(ok=True, structured=payload, cost_cny=Decimal("0"),
                     model_env="CHEAP_WORKER_MODEL")


class StubAnalyzer:
    def __init__(self, action="APPROVE"):
        self.calls = []
        self.action = action

    def analyze(self, purpose, prompt, schema):
        self.calls.append(purpose)
        return _R(action=self.action, reason="t",
                summary="大盘缩量整理", watch="关注量能")


class _Order:
    def __init__(self, oid, sym):
        self.order_id = oid
        self.symbol = sym
        self.side = "buy"
        self.quantity = 100
        self.limit_price = 10.0
        self.status = "open"


class _Acct:
    def __init__(self):
        self.orders = {"o1": _Order("o1", "600176")}


class _Engine:
    def __init__(self):
        self.account = _Acct()
        self.cancelled = []

    def cancel(self, oid):
        self.cancelled.append(oid)
        self.account.orders[oid].status = "cancelled"


@pytest.fixture
def env(tmp_path):
    conn = _mkconn(tmp_path)
    eng = _Engine()
    ana = StubAnalyzer()
    return conn, eng, ana, LiveReview(conn, ana, eng)


def test_no_change_and_slot_idempotent(env):
    conn, _, _, lr = env
    assert lr.maybe_review("2026-12-07T10:05:00+08:00") == "no_change"
    row = conn.execute("SELECT wake_reason FROM market_wake_event").fetchone()
    assert row["wake_reason"] == "NO_CHANGE"
    assert lr.maybe_review("2026-12-07T10:05:30+08:00") == "skip"   # 同槽不重复
    assert lr.maybe_review("2026-12-07T10:07:00+08:00") == "skip"   # 非整 5 分槽
    assert lr.maybe_review("2026-12-07T10:10:00+08:00") == "no_change"


def test_material_change_reviews_active_symbols(env):
    conn, eng, ana, lr = env
    conn.execute("INSERT INTO official_document VALUES ('d1')")
    conn.commit()
    assert lr.maybe_review("2026-12-07T10:05:00+08:00") == "reviewed:1"
    assert "trader_periodic_review" in ana.calls
    assert eng.cancelled == []                                       # APPROVE 不撤单
    assert eng.account.orders["o1"].status == "open"


def test_veto_cancels_open_orders(env):
    conn, eng, ana, lr = env
    ana.action = "VETO"
    conn.execute("INSERT INTO discovery_item (id) VALUES ('x1')")
    conn.commit()
    assert lr.maybe_review("2026-12-07T10:05:00+08:00").startswith("reviewed")
    assert eng.cancelled == ["o1"]
    assert conn.execute("SELECT COUNT(*) n FROM audit_log WHERE action='trader_veto'").fetchone()["n"] == 1


def test_brief_enqueue_and_dedupe(env, monkeypatch):
    conn, eng, ana, lr = env
    import src.market_assistant.notifications.outbox as ob_mod
    monkeypatch.setattr(ob_mod, "push_enabled", lambda p: True)
    conn.execute("INSERT INTO discovery_item (id, adapter_id, retrieved_at) VALUES ('x1', 'l2_flash', '2026-12-07T02:20:00')")
    conn.commit()
    nid = lr.maybe_brief("2026-12-07T10:30:00+08:00")
    assert nid
    row = conn.execute("SELECT title, status FROM notification WHERE notif_id=?", (nid,)).fetchone()
    assert row["title"] == "简报 10:30" and row["status"] == "pending"
    assert lr.maybe_brief("2026-12-07T10:30:30+08:00") is None       # 同槽不重复


def test_brief_off_slot_and_evening(env, monkeypatch):
    conn, eng, ana, lr = env
    import src.market_assistant.notifications.outbox as ob_mod
    monkeypatch.setattr(ob_mod, "push_enabled", lambda p: True)
    assert lr.maybe_brief("2026-12-07T16:00:00+08:00") is None       # 盘后非简报时段
    conn.execute("INSERT INTO discovery_item (id, adapter_id, retrieved_at) VALUES ('eve1', 'l2_flash', '2026-12-07T13:20:00')")
    conn.commit()
    assert lr.maybe_brief("2026-12-07T21:00:00+08:00")              # 21:00 复盘版

def test_env_toggles(tmp_path, monkeypatch):
    conn = _mkconn(tmp_path)
    monkeypatch.setenv("MA_REVIEW_INTERVAL_MINUTES", "0")
    monkeypatch.setenv("MA_BRIEF_ENABLED", "0")
    lr = LiveReview(conn, StubAnalyzer())
    assert lr.maybe_review("2026-12-07T10:05:00+08:00") == "disabled"
    assert lr.maybe_brief("2026-12-07T21:00:00+08:00") is None

    monkeypatch.setenv("MA_REVIEW_INTERVAL_MINUTES", "10")
    monkeypatch.setenv("MA_BRIEF_ENABLED", "1")
    monkeypatch.setenv("MA_BRIEF_MINUTES", "15,45")
    lr = LiveReview(conn, StubAnalyzer())
    assert lr.maybe_review("2026-12-07T10:05:00+08:00") == "skip"     # 非 10 分槽
    assert lr.maybe_review("2026-12-07T10:10:00+08:00") == "no_change"
    assert lr.maybe_brief("2026-12-07T10:30:00+08:00") is None       # :30 不在 15,45
    import src.market_assistant.notifications.outbox as ob_mod
    monkeypatch.setattr(ob_mod, "push_enabled", lambda p: True)
    conn.execute("INSERT INTO discovery_item (id, adapter_id, retrieved_at) VALUES ('env1', 'l2_flash', '2026-12-07T02:30:00')")
    conn.commit()
    assert lr.maybe_brief("2026-12-07T10:45:00+08:00")              # :45 触发
