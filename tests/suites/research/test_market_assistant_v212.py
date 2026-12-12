"""v212/v213：深研可证伪化 prompt + 板块集中度告警 + 论据随 API 下发。

v213 修正（三处测试设计错误，产品零改动）：
①prompt 测试的种子必须不带 deep——v116 幂等"deep 非空跳过"，带 deep 走不到
  LLM（az.calls==0 的根因）；
②集中度告警测试须先统一三只标的的板块（夹具默认配了不同板块，期望 1.0 是
  错账）；
③"分散安静"场景须用 3 标 × 3 板块（2 只对半开 = 50% 必然告警，场景凑不出
  分散）。
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant import db as madb
from market_assistant import live_workbench as lw
from market_assistant import nightly_screen


class _R:
    ok = True
    model_env = "test"
    error = None

    def __init__(self, structured):
        self.structured = structured


class Az:
    def __init__(self):
        self.calls = 0
        self.last_prompt = None
        self.last_schema = None

    def analyze(self, purpose, prompt, schema=None):
        self.calls += 1
        self.last_prompt = prompt
        self.last_schema = schema
        return _R({"support": ["论据A"], "against": ["反证B"], "unknowns": [],
                   "tomorrow_triggers": ["触发C"], "invalidations": ["失效D"]})


@pytest.fixture()
def conn(tmp_path):
    c = madb.open_db(tmp_path / "assistant.db")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE IF NOT EXISTS instrument("
              " symbol TEXT PRIMARY KEY, code6 TEXT, name TEXT, exchange TEXT,"
              " is_etf INTEGER, is_st INTEGER, list_status TEXT, sector TEXT)")
    c.execute("INSERT OR REPLACE INTO instrument"
              "(symbol, code6, name, exchange, is_etf, is_st, list_status, sector)"
              " VALUES('600176.SH','600176','中国巨石','SH',0,0,'L','建材')")
    c.execute("INSERT OR REPLACE INTO instrument"
              "(symbol, code6, name, exchange, is_etf, is_st, list_status, sector)"
              " VALUES('000823.SZ','000823','超声电子','SZ',0,0,'L','电子')")
    c.execute("INSERT OR REPLACE INTO instrument"
              "(symbol, code6, name, exchange, is_etf, is_st, list_status, sector)"
              " VALUES('600519.SH','600519','贵州茅台','SH',0,0,'L','白酒')")
    c.commit()
    yield c
    c.close()


def _cand(c, sym, rank, deep=None):
    note = {"name": sym}
    if deep is not None:
        note["deep"] = deep
    c.execute("INSERT OR REPLACE INTO candidate_list"
              "(list_date, symbol, source, rank, note) VALUES('2026-12-11',?,?,?,?)",
              (sym, "nightly_screen", rank, json.dumps(note, ensure_ascii=False)))
    c.commit()


def test_deep_prompt_falsifiability(conn):
    # v213：种子不带 deep（v116 幂等——deep 非空即跳过，走不到 LLM）
    _cand(conn, "600176.SH", 1)
    az = Az()
    nightly_screen.deep_research(conn, az, day="2026-12-11")
    assert az.calls == 1
    p = az.last_prompt
    assert "可证伪" in p and "如果回暖" in p        # 双向条件句禁令注入
    assert "标注来源" in p                          # 价位来源标注
    assert "触发价" in p                            # triggers 可核对性


def test_sector_concentration_warning(conn):
    # v213：先统一板块再断言（夹具三标的默认不同板块）
    conn.execute("UPDATE instrument SET sector='建材'")
    conn.commit()
    for i, sym in enumerate(("600176.SH", "000823.SZ", "600519.SH")):
        _cand(conn, sym, i + 1)
    r = nightly_screen.sector_concentration(conn, "2026-12-11", threshold=0.4)
    assert r["warning"] is True and r["top_sector"] == "建材"
    assert r["share"] == pytest.approx(1.0) and r["top_n"] == 3
    a = conn.execute("SELECT COUNT(*) n FROM audit_log"
                     " WHERE action='sector_concentration_warning'").fetchone()
    assert a["n"] == 1


def test_sector_concentration_quiet_when_spread(conn):
    # v213：3 标 × 3 板块（top 占比 1/3 < 0.4）才是真分散；
    # 2 只对半开 = 50% 必然告警，不能用作"安静"场景
    for i, sym in enumerate(("600176.SH", "000823.SZ", "600519.SH")):
        _cand(conn, sym, i + 1)
    r = nightly_screen.sector_concentration(conn, "2026-12-11", threshold=0.4)
    assert r["warning"] is False and r["top_n"] == 1
    # v213：产品侧 share=round(share,3)=0.333，与 1/3 差 3.3e-4，
    # 默认 approx(rel=1e-6) 容不下——显式 abs=1e-3
    assert r["share"] == pytest.approx(1 / 3, abs=1e-3)


def test_advisor_candidates_carries_arguments_and_sector(conn):
    _cand(conn, "600176.SH", 1, {
        "support": ["中标玻纤大单 5 亿", {"condition": "回踩 12 不破"}],
        "against": ["估值分位偏高"]})
    rows = lw.advisor_candidates(conn)
    row = next(r for r in rows if r["symbol"] == "600176.SH")
    assert row["support_n"] == 2 and row["against_n"] == 1
    assert "中标玻纤大单 5 亿" in row["support"]
    assert any("回踩 12 不破" in s for s in row["support"])  # dict 归一
    assert row["against"] == ["估值分位偏高"]
    assert row["sector"] == "建材"
