"""v218：简报双群分级 + 挂单≠买入措辞纪律。"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import db as madb
from market_assistant import live_review


class _R:
    ok = True
    model_env = "test"
    error = None

    def __init__(self, structured):
        self.structured = structured


class Az:
    def __init__(self):
        self.calls = 0
        self.prompts = []

    def analyze(self, purpose, prompt, schema=None):
        self.calls += 1
        self.prompts.append(prompt)
        return _R({"themes": [{"name": "测试", "what": "w", "why": "y", "watch": "x"}],
                   "overall": "总体平稳"})


def _mk(conn):
    # v219：建表一律 IF NOT EXISTS——audit_log/market_wake_event/llm_analysis_run/
    # system_metric 是 open_db 核心表，裸 CREATE 撞"already exists"（v207 纪律）
    conn.execute("CREATE TABLE IF NOT EXISTS audit_log(id INTEGER PRIMARY KEY, at TEXT, actor TEXT, action TEXT, detail_json TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS notification(notif_id TEXT PRIMARY KEY, channel TEXT, title TEXT, body TEXT, dedup_key TEXT, priority TEXT, status TEXT, attempts INTEGER, next_retry_at TEXT, created_at TEXT, sent_at TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS discovery_item(discovery_id TEXT PRIMARY KEY, adapter_id TEXT, route_id TEXT, title TEXT, retrieved_at TEXT, triage TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS strategy_funnel_daily(day TEXT, symbol TEXT, strategy_id TEXT, stage TEXT, reason TEXT, ref_id TEXT, count INTEGER, created_at TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS market_wake_event(wake_id TEXT PRIMARY KEY, run_id TEXT, symbol TEXT, strategy_id TEXT, wake_key TEXT, wake_reason TEXT, bar_ts TEXT, detail TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS llm_analysis_run(run_id TEXT PRIMARY KEY, purpose TEXT, model TEXT, ok INTEGER, cost_cny REAL, created_at TEXT)")
    conn.commit()


def _item(conn, did, imp, rel, minutes_ago=60):
    # v225：按 db.py 真实 DDL（_SCHEMA_V22）全 NOT NULL 列显式插入——adapter_version/
    # source_item_id/raw_payload_hash/first_seen_at 均为裸 NOT NULL，缺一即炸
    from datetime import datetime, timedelta
    ts = (datetime.now() - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    conn.execute("INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version,"
                 " route_id, source_item_id, title, raw_payload_hash, first_seen_at,"
                 " retrieved_at, triage) VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (did, "l2_flash", "0.1.5", f"route-{did}", f"sid-{did}",
                  f"标题{did}", f"h-{did}", ts, ts,
                  json.dumps({"importance": imp, "relevance": rel})))
    conn.commit()


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    c = madb.open_db(tmp_path / "assistant.db")
    c.row_factory = sqlite3.Row
    _mk(c)
    # v224：triage 列是运行时幂等迁移加的（v74 ensure_columns），全新测试库
    # 必须先跑真实迁移——生产路径同款，不绕
    from market_assistant import triage as _triage
    _triage.ensure_columns(c)
    # v221：真实代码函数内惰性导入——补丁打到 outbox 本体；体内引用同步 dedup_key
    import market_assistant.notifications.outbox as _ob
    def _fake_enqueue(c_, ch, t, b, dedup_key, priority="p2"):
        # v226：产品把返回值写进审计 detail_json 做 json.dumps——必须返回字符串
        # 句柄（`or` 短路会返回真值 Cursor，序列化即炸；v220 冒烟"真值无碍"结论有误）
        c_.execute("INSERT INTO notification(notif_id, channel, title, body, dedup_key,"
                   " priority, status, attempts, created_at) VALUES(?,?,?,?,?,?,'pending',0,'t')",
                   (f"n-{dedup_key}", ch, t, b, dedup_key, priority))
        return f"n-{dedup_key}"
    monkeypatch.setattr(_ob, "enqueue", _fake_enqueue)
    monkeypatch.setenv("MA_BRIEF_ENABLED", "1")   # v222：env 派生（无模块属性）
    yield c
    c.close()


def _rv(c):
    return live_review.LiveReview(c, Az())


def test_high_importance_routes_to_strategy(conn):
    _item(conn, "d1", "high", 0.1)
    rv = _rv(conn)
    nid = rv.maybe_brief("2026-12-11T10:30:00+08:00")
    assert nid
    row = conn.execute("SELECT channel, body FROM notification").fetchone()
    assert row["channel"] == "qq:strategy"
    # v227：纪律在 prompt 侧（test_discipline_in_prompt 专测），正文由模型生成
    # 不复述纪律属正常——此处不再越界断言正文
    a = json.loads(conn.execute("SELECT detail_json d FROM audit_log"
                                " WHERE action='brief_generated'").fetchone()["d"])
    assert a["route"] == "qq:strategy" and a["hot"] is True


def test_low_items_stay_on_ops(conn):
    _item(conn, "d1", "low", 0.1)
    _item(conn, "d2", "medium", 0.2)
    rv = _rv(conn)
    rv.maybe_brief("2026-12-11T10:30:00+08:00")
    row = conn.execute("SELECT channel FROM notification").fetchone()
    assert row["channel"] == "qq:ops"


def test_position_related_upgrades(conn):
    _item(conn, "d1", "low", 0.8)
    rv = _rv(conn)
    rv.maybe_brief("2026-12-11T10:30:00+08:00")
    assert conn.execute("SELECT channel FROM notification").fetchone()["channel"] == "qq:strategy"


def test_web_channel_not_upgraded(conn, monkeypatch):
    monkeypatch.setenv("MA_BRIEF_CHANNEL", "web")
    _item(conn, "d1", "high", 0.9)
    rv = _rv(conn)
    rv.maybe_brief("2026-12-11T10:30:00+08:00")
    assert conn.execute("SELECT channel FROM notification").fetchone()["channel"] == "web"


def test_discipline_in_prompt(conn):
    _item(conn, "d1", "low", 0.1)
    rv = _rv(conn)
    rv.maybe_brief("2026-12-11T10:30:00+08:00")
    assert any("挂单≠买入" in p for p in rv.analyzer.prompts)


def test_weekend_no_brief(conn):
    """v236：周六/周日不发简报（相对化取"本周六"——v210 纪律，禁写死绝对日期）。"""
    from datetime import datetime, timedelta
    d = datetime.now()
    sat = d + timedelta(days=(5 - d.weekday()) % 7)
    iso = sat.strftime("%Y-%m-%dT10:30:00+08:00")
    rv = _rv(conn)
    assert rv.maybe_brief(iso) is None
    assert conn.execute("SELECT COUNT(*) n FROM notification").fetchone()["n"] == 0
