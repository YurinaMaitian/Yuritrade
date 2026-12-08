"""v130 回归：候选三委员会（议题>情报>量化，多源消费）。"""
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_fwd = types.ModuleType("market_assistant.forward")
_fwd._strategy_inputs = lambda conn, day, syms: ({}, {})
sys.modules.setdefault("market_assistant.forward", _fwd)

from market_assistant import db as madb
from market_assistant import event_cards, issue_tracker, nightly_screen
from market_assistant.scripts.universe_seed import CREATE_INSTRUMENT


@pytest.fixture
def conn(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.executescript(CREATE_INSTRUMENT)
    event_cards.ensure_table(c)
    issue_tracker.ensure_tables(c)
    for sym, c6, nm in [("600176.SH", "600176", "中国巨石"),
                        ("000823.SZ", "000823", "超声电子"),
                        ("600519.SH", "600519", "贵州茅台"),
                        ("300502.SZ", "300502", "新易盛")]:
        c.execute("INSERT INTO instrument(symbol,code6,name,exchange,is_etf,is_st,list_status)"
                  " VALUES(?,?,?,?,0,0,'L')",
                  (sym, c6, nm, "SH" if sym.endswith("SH") else "SZ"))
    c.execute("INSERT INTO candidate_list(list_date,source,symbol,rank,note)"
              " VALUES(?,?,?,?,?)",
              ("2026-12-08", "nightly_screen", "600176.SH", 1,
               json.dumps({"name": "中国巨石", "deep": {"support": ["s"]}},
                          ensure_ascii=False)))
    c.execute("INSERT INTO candidate_list(list_date,source,symbol,rank,note)"
              " VALUES(?,?,?,?,?)",
              ("2026-12-08", "nightly_screen", "000823.SZ", 2,
               json.dumps({"name": "超声电子"}, ensure_ascii=False)))

    def _card(did, title, what, why):
        c.execute("INSERT INTO discovery_item(discovery_id,adapter_id,adapter_version,"
                  "route_id,source_item_id,title,raw_payload_hash,first_seen_at,retrieved_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?)",
                  (did, "l2_flash", "0.1.3", "ths", "s" + did, title, "h",
                   "2026-12-08T01:00:00", "2026-12-08T01:00:00"))
        c.execute("INSERT INTO event_card(card_id,discovery_id,theme,what,why,watch,"
                  "importance,actionability,wake_status,created_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("c_" + did, did, title[:20], what, why, "w", "high", "watch",
                   "archived", "2026-12-08T02:00:00"))
    _card("d1", "贵州茅台：飞天提价传闻发酵", "渠道调研受益方", "受益 涨价 支撑")
    _card("d2", "超声电子：大股东减持计划", "股东减持承压", "承压 利空 风险")
    c.execute("INSERT INTO tracked_issue(issue_id,title,symbol,status,source_card_id,"
              "week_bucket,created_at) VALUES(?,?,?,?,?,?,?)",
              ("manual_t1", "AI算力景气跟踪", "300502", "monitoring", None,
               "2026-W50", "2026-12-08T00:00:00"))
    c.commit()
    return c


def test_partition_order_dedup_preserve(conn):
    out = nightly_screen.build_partitioned(conn, "2026-12-08", total=4,
                                             run_screen=False)
    rows = conn.execute("SELECT symbol, source, rank, note FROM candidate_list"
                        " WHERE list_date='2026-12-08' ORDER BY rank").fetchall()
    plan = [(r["symbol"], r["source"]) for r in rows]
    assert ("300502.SZ", "issue_watch") == plan[0]      # 议题优先
    assert ("600519.SH", "intel_signal") == plan[1]     # 情报（方向过滤后）
    assert plan[2][1] == "nightly_screen" and plan[3][1] == "nightly_screen"
    assert "000823.SZ" in [p[0] for p in plan]          # 利空提及不提名但量化保留
    n1 = json.loads(rows[2]["note"])
    assert n1.get("deep", {}).get("support") == ["s"]   # deep 结果保留
    n_intel = json.loads(rows[1]["note"])
    assert n_intel["intel_hits"] >= 1 and n_intel["name"] == "贵州茅台"


def test_deep_research_covers_all_sources(conn):
    class _O:
        ok = True

    class _Az:
        def analyze(self, purpose, prompt, schema=None):
            o = _O()
            o.structured = {"support": ["x"], "against": ["y"], "unknowns": [],
                            "tomorrow_triggers": ["t"], "invalidations": ["i"]}
            return o

    nightly_screen.build_partitioned(conn, "2026-12-08", total=4, run_screen=False)
    d = nightly_screen.deep_research(conn, _Az(), "2026-12-08", limit=10)
    # 600176 的 deep 被分区保留 → 跳过；其余 3 只新研
    assert d["deep_done"] == 3 and d["skipped"] == 1, d


def test_norm_symbol():
    assert nightly_screen._norm_symbol("600176") == "600176.SH"
    assert nightly_screen._norm_symbol("000823") == "000823.SZ"
    assert nightly_screen._norm_symbol("600176.SH") == "600176.SH"
    assert nightly_screen._norm_symbol("12345") is None
