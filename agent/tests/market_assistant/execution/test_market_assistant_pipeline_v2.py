"""v109 回归锁：今日新链路（筛选/深研/碰撞/守卫/议题/假设/归因/审计 API）的权威测试。

每条链路一个主断言；全部走 open_db 真实 schema（平行命名坑的教训）。
"""
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest

from src.market_assistant import db as ma_db
from src.market_assistant import nightly_screen as NS
from src.market_assistant import event_react as ER
from src.market_assistant import issue_tracker as TW
from src.market_assistant import experience as HY
from src.market_assistant import reviews_daily as RD
from src.market_assistant import live_workbench as LW
from src.market_assistant.broker.engine import BrokerEngine, PaperAccount, OrderRequest
from src.market_assistant.llm.analyzer import LlmResult

SYM = "600176.SH"


class StubAna:
    def __init__(self, **payload):
        self.payload = payload
        self.calls = []

    def analyze(self, purpose, prompt, schema):
        self.calls.append(purpose)
        return LlmResult(ok=True, structured=dict(self.payload),
                         cost_cny=Decimal("0"), model_env="x")


@pytest.fixture
def conn(tmp_path):
    c = ma_db.open_db(tmp_path / "v109.db")
    from src.market_assistant.scripts.universe_seed import CREATE_INSTRUMENT
    from src.market_assistant import triage as _triage
    c.execute(CREATE_INSTRUMENT)   # instrument 由播种器建表（非核心 schema），列定义与生产同源
    try:
        c.execute("ALTER TABLE discovery_item ADD COLUMN triage TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        c.execute("ALTER TABLE discovery_item ADD COLUMN filter_flags TEXT DEFAULT '{}'")
    except sqlite3.OperationalError:
        pass
    from src.market_assistant import event_cards as _ec
    _ec.ensure_table(c)   # event_card 同为运行期表
    _triage.ensure_columns(c)
    c.execute("INSERT INTO instrument(symbol, code6, name, exchange, is_etf, is_st, list_status, seeded_at)"
              " VALUES(?,?,?,?,?,?,?,?)", (SYM, "600176", "中国巨石", "SH", 0, 0, "L", "t"))
    d = date(2026, 11, 28)
    added = 0
    while added < 65:
        if d.weekday() < 5:
            ds = d.isoformat()
            c.execute("INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high, low, close,"
                      " volume, price_caliber, is_final) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (SYM, "akshare_daily", f"{ds}T15:00:00+08:00", "10", "10.2", "9.9",
                       "10", 20000000, "raw", 1))
            added += 1
        d -= timedelta(days=1)
    c.execute("INSERT INTO minute_bar(symbol, source, bar_end_ts, open, high, low, close,"
              " volume, price_caliber, is_final) VALUES(?,?,?,?,?,?,?,?,?,?)",
              (SYM, "akshare_forward", "2026-12-08T10:00:00+08:00", "10", "10.3",
               "10.05", "10.2", 500000, "raw", 1))
    c.execute("INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version, route_id,"
              " source_item_id, title, raw_payload_hash, first_seen_at, retrieved_at, triage)"
              " VALUES('d1','l2_flash','0.1.3','em','s1','中国巨石获量子订单','h','t',"
              " '2026-12-08T01:00:00+00:00','{}')")
    c.commit()
    return c


def test_screen_core_schema(conn):
    r = NS.screen(conn, day="2026-12-08")
    assert r["picked"] == 1
    row = conn.execute("SELECT source, rank, note FROM candidate_list WHERE list_date='2026-12-08'").fetchone()
    assert row["source"] == "nightly_screen" and "20日均额" in row["note"]


def test_deep_research_merges_note(conn):
    NS.screen(conn, day="2026-12-08")
    ana = StubAna(support=["a"], against=["b"], unknowns=[], tomorrow_triggers=["t1"], invalidations=[])
    dr = NS.deep_research(conn, ana, day="2026-12-08")
    assert dr["deep_done"] == 1
    note = json.loads(conn.execute("SELECT note FROM candidate_list WHERE list_date='2026-12-08'").fetchone()[0])
    assert note["deep"]["tomorrow_triggers"] == ["t1"]


def test_event_scan_hit_and_order(conn):
    NS.screen(conn, day="2026-12-08")
    conn.execute("UPDATE discovery_item SET triage=? WHERE discovery_id='d1'",
                 (json.dumps({"importance": "critical"}),))
    conn.commit()
    acct = PaperAccount("t", Decimal("100000"))
    eng = BrokerEngine(acct, order_ttl_minutes=15)
    r = ER.scan(conn, day="2026-12-08", engine=eng, now_iso="2026-12-08T10:00:00+08:00")
    assert r["hits"] == 1 and len(eng.account.orders) == 1


def test_event_guard_cancels_on_invalidation(conn):
    conn.execute("INSERT INTO entry_plan(entry_plan_id, signal_id, playbook_id, playbook_version,"
                 " symbol, side, zone_lower_raw, zone_upper_raw, trigger_definition,"
                 " reference_price_raw, invalidation_price_raw, valid_from, valid_until,"
                 " order_type, order_ttl_minutes, max_chase_pct, price_caliber,"
                 " feature_snapshot_hash, config_hash, used, created_at)"
                 " VALUES('p1','s1','event_technical_v1','v1',?,'buy','10.0','10.2','hit',"
                 " '10.1','9.95','f','u','limit',15,0.002,'raw','h','c',0,'t')", (SYM,))
    acct = PaperAccount("t2", Decimal("100000"))
    eng = BrokerEngine(acct, order_ttl_minutes=15)
    o = eng.submit(OrderRequest("c1", SYM, "buy", 100, "limit", Decimal("10.1"),
                                "2026-12-08T10:00:00+08:00"), trade_date="2026-12-08")
    assert ER.intraday_guard(conn, eng, SYM, "9.90") == 1
    assert eng.account.orders[o.order_id].status == "canceled"


def test_topic_auto_create(conn):
    conn.execute("INSERT INTO event_card(card_id, discovery_id, theme, what, why, watch,"
                 " importance, actionability, wake_status, model_env, cost_cny, created_at)"
                 " VALUES('c1','d1','量子炒作','澄清公告','估值背离','','critical',"
                 " 'trader_review','wake_logged','x','0','2026-12-08T02:00:00+00:00')")
    conn.commit()
    r = TW.auto_create(conn, day="2026-12-08")
    assert r["created"] == 1
    assert conn.execute("SELECT COUNT(*) FROM issue_node").fetchone()[0] == 4
    assert TW.auto_create(conn, day="2026-12-08")["created"] == 0


def test_hypothesis_absorb_and_brier(conn):
    ana = StubAna(hypothesis_title="节前减仓", claim="春节前偏弱",
                  confidence=0.7, resolve_by="2027-02-10")
    r = HY.absorb(conn, ana, "我觉得春节前一周会偏弱，这是经验")
    assert r and r["confidence"] == "0.7"
    assert HY.resolve(conn, r["forecast_id"], "no") == "0.4900"


def test_hypotheses_feed_and_dup_collapse(conn):
    HY.ensure_tables(conn)
    conn.execute("INSERT INTO folk_hypothesis(hypothesis_id, title, statement, source, status, created_at)"
                 " VALUES('h1','t','stmt','user','proposed','2026-12-08T02:00:00+00:00')")
    conn.execute("INSERT INTO folk_forecast(forecast_id, hypothesis_id, claim, confidence, as_of,"
                 " resolve_by, created_at) VALUES('f1','h1','c','0.7','t','2027-02-10','t')")
    conn.execute("INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version, route_id,"
                 " source_item_id, title, raw_payload_hash, first_seen_at, retrieved_at)"
                 " VALUES('d2','l2_flash','0.1.3','em','s2','中国巨石：回购进展公告','h','t',"
                 " '2026-12-08T01:05:00+00:00')")
    conn.execute("INSERT INTO discovery_item(discovery_id, adapter_id, adapter_version, route_id,"
                 " source_item_id, title, raw_payload_hash, first_seen_at, retrieved_at)"
                 " VALUES('d3','l2_flash','0.1.3','em','s3','中国巨石：回购进展公告（更新）','h','t',"
                 " '2026-12-08T01:06:00+00:00')")
    conn.commit()
    assert LW.hypotheses_feed(conn)[0]["hypothesis_id"] == "h1"
    items = LW.discovery_list(conn, 30)
    dups = {x["discovery_id"]: x["dup_count"] for x in items}
    assert 2 in dups.values() and len(items) == 2  # d2/d3 折叠为一组


def test_attribution_with_lag_and_slip(conn):
    conn.execute("INSERT INTO paper_order(order_id, client_order_id, account_id, symbol, side,"
                 " order_type, quantity, limit_price, decision_ts, status, receive_seq,"
                 " created_at, updated_at) VALUES('o1','cc1','a','600176.SH','buy','limit',"
                 " 100,'10.00','2026-12-08T10:00:00+08:00','filled',1,"
                 " '2026-12-08T10:00:00+00:00','2026-12-08T10:06:00+00:00')")
    conn.execute("INSERT INTO paper_fill(fill_id, order_id, account_id, symbol, side, quantity,"
                 " price, amount, fee, source_ts, created_at) VALUES('f1','o1','a',?,'buy',"
                 " 100,'10.02','1002','5','2026-12-08T10:06:00+08:00','2026-12-08T10:06:00+00:00')", (SYM,))
    ana = StubAna(summary="s", good="g", problems="p", tomorrow="t")
    assert RD.build_review_package(conn, ana, day="2026-12-08")
    row = conn.execute("SELECT slip_bps_avg FROM daily_attribution WHERE day='2026-12-08'").fetchone()
    assert abs(row["slip_bps_avg"] - 20.0) < 0.5
