"""UNI-001~003 验收：夜间候选生成（初筛/深研/候选≠订单/宇宙快照）。"""
from decimal import Decimal
from pathlib import Path
import json
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.nightly import (
    ScreenParams, deterministic_screen, deep_research, snapshot_universe,
    load_universe, DEFAULT_DEEP_LIMIT,
)


def add_daily(conn, sym, days=25, base=10.0, vol=1_000_000):
    for i in range(days):
        d = f"2026-11-{i+1:02d}"
        conn.execute("INSERT OR REPLACE INTO minute_bar(symbol, source, bar_end_ts, open, high, low, close, volume, price_caliber, is_final) VALUES (?,?,?,?,?,?,?,?, 'raw', 1)",
                     (sym, "akshare_daily", f"{d}T15:00:00+08:00", str(base), str(base*1.01),
                      str(base*0.99), str(base), str(vol)))


@pytest.fixture
def conn(tmp_path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    yield c
    c.close()


# UNI-002：初筛保存理由与快照；candidate_list 不直接成为订单
def test_uni002_screen_and_snapshot(conn):
    add_daily(conn, "600176.SH", vol=20_000_000)     # 流动性高
    add_daily(conn, "000823.SZ", vol=500_000)       # 流动性低（<50M 均额? 500k×10=5M）
    add_daily(conn, "515880.SH", vol=1_000_000)     # 1M×10=10M → 也低于 50M
    cands = deterministic_screen(conn, "2026-12-01")
    syms = [c.symbol for c in cands]
    assert "600176.SH" in syms                      # 200M/日 > 50M 门槛
    snapshot_universe(conn, "2026-12-01", syms)
    rows = conn.execute("SELECT * FROM universe_snapshot WHERE as_of='2026-12-01'").fetchall()
    assert {r["symbol"] for r in rows} == set(syms)
    # 未入选原因落库
    skipped = conn.execute("SELECT symbol, note FROM candidate_list WHERE list_date='2026-12-01' AND source='nightly_skipped'").fetchall()
    assert len(skipped) == 2 and all("流动性" in s["note"] or "低价" in s["note"] for s in skipped)
    # 候选≠订单：没有任何订单被创建
    assert conn.execute("SELECT COUNT(*) FROM paper_order").fetchone()[0] == 0


def test_uni002_screen_params():
    p = ScreenParams(min_avg_amount_20d=Decimal("1"))
    assert p.require_ma20_above is False   # 默认关（v4 指令 #11）


# UNI-003：深研上限与失败留痕
def test_uni003_deep_research_limit_and_failures(conn):
    add_daily(conn, "600176.SH", vol=20_000_000)
    add_daily(conn, "000823.SZ", vol=20_000_000)
    cands = deterministic_screen(conn, "2026-12-01",
                                 ScreenParams(min_avg_amount_20d=Decimal("1")))
    assert {c.symbol for c in cands} == {"600176.SH", "000823.SZ"}
    calls = {"n": 0}
    def fake_llm(env, prompt, max_tokens):
        calls["n"] += 1
        if "000823" in prompt:
            return ({"wrong": True}, Decimal("0.01"))     # 失败路径
        return ({"symbol": "600176.SH", "support": "龙头", "against": "周期",
                 "unknowns": "海外需求", "trigger": "放量突破", "invalidation": "跌破20日线"},
                Decimal("0.01"))
    from src.market_assistant.llm.analyzer import Analyzer
    az = Analyzer(conn, call_llm=fake_llm)
    notes = deep_research(conn, "2026-12-01", cands, az, limit=DEFAULT_DEEP_LIMIT)
    assert calls["n"] >= 2 and len(notes) == 2   # 失败路径会重试一次（Analyzer 内）
    ok_note = json.loads(conn.execute(
        "SELECT note FROM candidate_list WHERE list_date='2026-12-01' AND symbol='600176.SH'"
        " AND source='nightly_screen'").fetchone()["note"])
    assert ok_note["deep_research"]["trigger"] == "放量突破"
    bad_note = json.loads(conn.execute(
        "SELECT note FROM candidate_list WHERE list_date='2026-12-01' AND symbol='000823.SZ'"
        " AND source='nightly_screen'").fetchone()["note"])
    assert bad_note["ok"] is False and "error" in bad_note   # 失败不静默


# UNI-001 精神：库内宇宙 ≠ 全市场，显式声明
def test_uni001_honest_universe_scope(conn):
    add_daily(conn, "600176.SH")
    uni = load_universe(conn, "2026-12-01")
    assert uni == ["600176.SH"]   # 只有库内标的，不虚构全市场
