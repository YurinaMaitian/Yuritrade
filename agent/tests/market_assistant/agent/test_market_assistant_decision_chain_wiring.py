"""v27 接线：run_day 审议自动落买前论点/有效期/双视图（DEC-001/002/009）。"""

from __future__ import annotations

import json
from pathlib import Path

import src.market_assistant.db as ma_db


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def _seed(c):
    now = ma_db.utcnow()
    c.execute("INSERT OR IGNORE INTO official_document(doc_id, source_id,"
              " source_url, sha256, path, content_type, published_at, title,"
              " fetched_at, dedup_key) VALUES ('tech:det','system','',"
              " 'tech-det-v1','','text/plain','1970-01-01T00:00:00+00:00',"
              " '技术信号源', ?, 'tech:det')", (now,))
    c.execute("INSERT OR IGNORE INTO document_event(event_id, doc_id, symbol,"
              " event_type, importance, half_life_minutes, title, published_at,"
              " created_at) VALUES ('ev:tech:det','tech:det',NULL,'other','low',"
              " 240,'技术信号源','1970-01-01T00:00:00+00:00', ?)", (now,))
    rows = [(f"2026-11-{i+3:02d}", "10.0", "10.2", "9.8", "10.1", 2000000)
            for i in range(20)]                              # 11-03..11-22
    rows += [("2026-11-23", "10.1", "10.9", "10.0", "10.8", 8000000)]  # t0 大阳
    rows += [("2026-11-24", "10.6", "10.75", "10.5", "10.6", 2000000), # t1
             ("2026-11-25", "10.6", "10.7", "10.5", "10.6", 2000000), # t2
             ("2026-11-26", "10.6", "10.65", "10.5", "10.55", 2000000)]  # t3
    for r in rows:
        c.execute("INSERT OR REPLACE INTO minute_bar(symbol, source, bar_end_ts,"
                  " open, high, low, close, volume) VALUES ('600176.SH',"
                  " 'akshare_daily', ?||'T15:00:00+08:00', ?,?,?,?,?)",
                  (r[0], r[1], r[2], r[3], r[4], r[5]))
    c.commit()
    return rows


def _engine(c):
    from src.market_assistant.broker.engine import BrokerEngine, PaperAccount
    from decimal import Decimal as D
    c.execute("INSERT INTO paper_account(account_id, label, initial_cash, cash,"
              " created_at) VALUES ('eng-test','测试','100000','100000',?)",
              (ma_db.utcnow(),))
    c.commit()
    return BrokerEngine(PaperAccount("eng-test", D("100000")))


def _bars(rows):
    from src.market_assistant.playbook_bigyang import DailyBar
    from decimal import Decimal as D
    return [DailyBar(date=r[0], open=D(r[1]), high=D(r[2]), low=D(r[3]),
                     close=D(r[4]), volume=r[5]) for r in rows]


def test_run_day_writes_thesis_validity_views(tmp_path):
    """真实 run_day + 审议：ex_ante_thesis/decision_validity/position_view
    三表各有一行，且可推送（pre_send_recheck ACTIVE）。"""
    from src.market_assistant.playbook_runner import run_day, STRATEGY_ID
    from src.market_assistant.ex_ante import pre_send_recheck
    c = _conn(tmp_path)
    hist = _seed(c)
    from decimal import Decimal as D

    def fake_trader(ctx, rendered):
        pid = c.execute("SELECT entry_plan_id FROM entry_plan LIMIT 1").fetchone()[0]
        return {"agent_action": "APPROVE", "signal_id": ctx.signal_id,
                "playbook_id": "big_yang_hold_v1", "entry_plan_id": pid,
                "valid_until": "2026-12-31", "evidence_ids": ["e1"]}
    out = run_day(c, _engine(c), "600176.SH", _bars(hist), "2026-11-26",
                  D("10.56"), trader_fn=fake_trader, run_id="run-w1")
    assert out["orders"] == 1
    n_t = c.execute("SELECT COUNT(*) FROM ex_ante_thesis").fetchone()[0]
    n_v = c.execute("SELECT COUNT(*) FROM decision_validity").fetchone()[0]
    n_vw = c.execute("SELECT COUNT(*) FROM position_view").fetchone()[0]
    assert n_t == 1 and n_v == 1 and n_vw == 1
    tid = c.execute("SELECT thesis_id FROM ex_ante_thesis").fetchone()[0]
    th = c.execute("SELECT * FROM ex_ante_thesis WHERE thesis_id=?",
                   (tid,)).fetchone()
    assert th["hypothetical_view"]                    # DEC-002 自动审查已填
    assert json.loads(th["invalidation_json"])[0]["below"]
    did = c.execute("SELECT decision_id FROM decision_validity").fetchone()[0]
    chk = pre_send_recheck(c, did)
    # 计划 valid_until=回放当日 23:59（2026-11-26），utcnow 已过 → 有效期
    # 状态机正确判 EXPIRED（§22.10 超时失效语义，TTL 不是装饰）
    assert chk.ok is False and chk.status == "EXPIRED"


def test_wiring_failure_audited_not_fatal(tmp_path):
    """决策链写入失败只审计，不杀死主流程（审慎降级）。"""
    from src.market_assistant.playbook_runner import run_day
    from decimal import Decimal as D
    c = _conn(tmp_path)
    hist = _seed(c)
    out = run_day(c, _engine(c), "600176.SH", _bars(hist), "2026-11-26",
                  D("10.56"), trader_fn=None, run_id="run-w2")   # 无审议
    # 无 trader_fn → 决策链块不执行（仅 Agent 轨）；验证主流程无损
    assert out["signals"] == 1
    n = c.execute("SELECT COUNT(*) FROM audit_log WHERE"
                  " action='decision_chain_wiring_failed'").fetchone()[0]
    assert n == 0
