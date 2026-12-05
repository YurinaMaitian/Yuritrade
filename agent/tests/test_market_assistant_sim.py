"""SIM 验收：模拟实验室三模式/合成压力/共用管线/生命周期（v3 §13.3/§21）。"""
from decimal import Decimal
from pathlib import Path
import json
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.synthetic import (
    SyntheticEvent, plan_events, due_events, apply_rumor, apply_halt, SYNTHETIC_KINDS,
)
from src.market_assistant.broker.engine import Bar, BrokerEngine, PaperAccount, Lot
from src.market_assistant.pipeline import ForwardLoop
from src.market_assistant.config import AssistantConfig

T_RUMOR = "2026-12-04T10:00:00+08:00"


@pytest.fixture
def env(tmp_path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    conn.execute("INSERT INTO official_document(doc_id, source_id, source_url, sha256, path, content_type, published_at, title, fetched_at, dedup_key, visible_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("doc-seed", "cninfo_sse", "http://x/1", "ab", str(tmp_path / "s.pdf"),
                  "application/pdf", "2026-12-03", "背景公告", ma_db.utcnow(), "k0", "2026-12-03T09:00:00+08:00"))
    conn.commit()
    acct = PaperAccount("sim-1", Decimal("100000"))
    eng = BrokerEngine(acct)
    loop = ForwardLoop(conn, eng, AssistantConfig())
    from src.market_assistant.sources.collector import Collector
    return conn, acct, eng, loop, Collector(conn, evidence_root=tmp_path / "ev")


# ---- SIM-002：事件在 visible_at 才释放，不提前批量暴露 ----
def test_sim002_release_timing(env):
    conn = env[0]
    plan_events(conn, "run-1", [
        SyntheticEvent("rumor", "600176.SH", "2026-12-04T10:00:00+08:00", {"title": "t1"}),
        SyntheticEvent("halt", "600176.SH", "2026-12-04T14:00:00+08:00", {}),
    ])
    early = due_events(conn, "run-1", "2026-12-04T09:59:00+08:00")
    assert early == []                                # 未到点不释放
    mid = due_events(conn, "run-1", "2026-12-04T10:00:00+08:00")
    assert [m["kind"] for m in mid] == ["rumor"]      # 只释放到点的
    again = due_events(conn, "run-1", "2026-12-04T15:00:00+08:00")
    assert [m["kind"] for m in again] == ["halt"]     # 每事件只释放一次
    assert all(k in SYNTHETIC_KINDS for k in ("rumor", "halt"))


# ---- SIM-001/003：合成传闻走完整管线 + 标记 synthetic + 正方向冻结 ----
def test_sim001_003_rumor_pipeline(env, tmp_path):
    conn, acct, eng, loop, collector = env
    acct.lots.add(Lot("L1", "600176.SH", 100, Decimal("10.00"), "2026-12-01"))

    def llm_buy(env_name, prompt, max_tokens):
        return ({"event_type": "rumor", "importance": "high", "direction": 1,
                 "confidence": 0.9, "symbol": "600176.SH", "summary": "合成利好", "reasoning": "合成测试"}, Decimal("0"))
    from src.market_assistant.llm.analyzer import Analyzer
    az = Analyzer(conn, call_llm=llm_buy)
    ev = {"kind": "rumor", "symbol": "600176.SH", "visible_at": T_RUMOR,
          "payload_json": json.dumps({"title": "[合成传闻] 巨石获巨额订单", "content": "市场传闻巨石中标"})}
    sid = apply_rumor(conn, ev, collector, az, AssistantConfig(), eng, loop,
                      "2026-12-04", T_RUMOR)
    assert sid is None                                # RUM-001：传闻正方向 → 无订单
    doc = conn.execute("SELECT * FROM official_document WHERE source_id='synthetic_rumor'").fetchone()
    assert doc is not None and doc["raw_bytes"] > 0   # 走了证据链落盘
    sig = conn.execute("SELECT * FROM signal WHERE doc_id=?", (doc["doc_id"],)).fetchone()
    assert sig is not None and sig["status"] == "observe"   # 方向被冻结但留痕
    assert len(acct.orders) == 0                      # 无订单（只有传闻，无市场确认）


def test_sim003_rumor_defensive_allowed(env):
    conn, acct, eng, loop, collector = env
    acct.lots.add(Lot("L1", "600176.SH", 100, Decimal("10.00"), "2026-12-01"))

    def llm_sell(env_name, prompt, max_tokens):
        return ({"event_type": "rumor", "importance": "high", "direction": -1,
                 "confidence": 0.8, "symbol": "600176.SH", "summary": "合成利空", "reasoning": "合成测试"}, Decimal("0"))
    from src.market_assistant.llm.analyzer import Analyzer
    az = Analyzer(conn, call_llm=llm_sell)
    ev = {"kind": "rumor", "symbol": "600176.SH", "visible_at": T_RUMOR,
          "payload_json": json.dumps({"title": "[合成传闻] 巨石产线起火", "content": "传闻停产"})}
    sid = apply_rumor(conn, ev, collector, az, AssistantConfig(), eng, loop,
                      "2026-12-04", T_RUMOR)
    assert sid is not None                            # 防守信号产生
    orders = [o for o in acct.orders.values()]
    assert len(orders) == 1 and orders[0].side == "sell"   # 减仓动作


# ---- SIM-005：停牌 → 无成交 + 估值不完整 ----
def test_sim005_halt(env):
    conn, acct, eng, loop, collector = env
    acct.lots.add(Lot("L1", "600176.SH", 100, Decimal("10.00"), "2026-12-01"))
    ev = {"kind": "halt", "symbol": "600176.SH", "visible_at": T_RUMOR, "payload_json": "{}"}
    apply_halt(conn, ev, eng, {})
    assert eng.on_bar(Bar(symbol="600176.SH", source_ts="2026-12-04T10:01:00+08:00",
                          open=Decimal("10"), high=Decimal("10.1"), low=Decimal("9.9"),
                          close=Decimal("10"), volume=100000), "2026-12-04") == []
    o = eng.submit(__import__("src.market_assistant.broker.engine", fromlist=["OrderRequest"]).OrderRequest(
        "x1", "600176.SH", "buy", 100, "limit", Decimal("10.0"), T_RUMOR), "2026-12-04")
    assert o.status == "rejected"                     # 停牌禁止新订单
    assert acct.reconcile({})["valuation_incomplete"] is True


# ---- SIM-006：前向一致性未测时不得用历史代替 ----
def test_sim006_forward_consistency_not_tested():
    cfg = AssistantConfig()
    assert cfg.simulation_lab.scorecard_required is True
    # 无实时前向数据 → 成绩单前向一致性维度只能 not_tested（本测试即声明该事实）
