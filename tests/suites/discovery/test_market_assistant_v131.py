"""v131 回归：盘中剧本模式 + DRYUP 反向门 + quiet 留痕 + 防爆涨。"""
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

_fwd = types.ModuleType("market_assistant.forward")
_fwd._strategy_inputs = lambda conn, day, syms: ({}, {})
sys.modules.setdefault("market_assistant.forward", _fwd)

from market_assistant import db as madb, market_features as mf
from market_assistant import nightly_screen, trader_ask
from market_assistant.scripts.universe_seed import CREATE_INSTRUMENT


@pytest.fixture
def conn(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    c.executescript(CREATE_INSTRUMENT)
    c.execute("INSERT INTO instrument(symbol,code6,name,exchange,is_etf,is_st,list_status)"
              " VALUES('600176.SH','600176','中国巨石','SH',0,0,'L')")
    return c


class _O:
    ok = True


def _bars6(c, last_close=10.2):
    for i in range(6):
        d = f"2026-12-{i+1:02d}"
        c.execute("INSERT INTO minute_bar(symbol,source,bar_end_ts,open,high,low,close,"
                  "volume,is_final) VALUES('600176.SH','akshare_daily',?,'10','10.5',"
                  "'9.8',?,1000,1)", (d + "T15:00:00", last_close))


class _ScenarioAz:
    def analyze(self, purpose, prompt, schema=None):
        captured["x"] = (purpose, prompt)
        o = _O()
        o.structured = {"scenarios": [
            {"name": "触线企稳", "premise": "缩量+距MA20 1%",
             "confirmation": "下影回收", "invalidation": "放量破线",
             "stance": "最接近", "position_note": "持有观察"},
            {"name": "破位", "premise": "板块走弱",
             "confirmation": "5分钟收不回", "invalidation": "收回线内",
             "stance": "需防", "position_note": "看你的失效条件"}],
            "disclaimer": "剧本非预测，未校准"}
        return o


captured = {}


def test_scenario_mode_with_short_name(conn):
    _bars6(conn)
    conn.commit()
    out = trader_ask.ask(conn, _ScenarioAz(), "巨石现在快碰20日线了，接下来会怎么走？")
    purpose, prompt = captured["x"]
    assert purpose == "trader_ask_scenario"
    assert "情景分析接口" in prompt and "技术摘要" in prompt
    assert "剧本A" in out["answer"] and "未校准" in out["answer"]


def test_chat_mode_untouched(conn):
    class _Az:
        def analyze(self, purpose, prompt, schema=None):
            captured["p"] = purpose
            o = _O()
            o.structured = {"answer": "基于E1"}
            return o
    trader_ask.ask(conn, _Az(), "今天600176的漏斗走到哪了")
    assert captured["p"] == "trader_ask"


def test_is_scenario_and_short_symbol(conn):
    assert trader_ask._is_scenario_question("接下来会怎么走？")
    assert not trader_ask._is_scenario_question("漏斗走到哪了")
    assert trader_ask._mentioned_symbols(conn, "巨石怎么看？") == ["600176.SH"]


def test_watcher_dryup_and_quiet_dedup(conn):
    for i in range(11):
        d = f"2026-11-{17+i:02d}"
        vol = 300 if i == 10 else 1000
        for t in ("09:31:00", "09:32:00", "09:33:00"):
            conn.execute("INSERT INTO minute_bar(symbol,source,bar_end_ts,open,high,"
                         "low,close,volume,is_final)"
                         " VALUES('600176.SH','akshare_forward',?,'10','10.2','9.9',"
                         "'10.1',?,1)", (f"{d}T{t}", vol))
    assert mf.watcher_tick(conn, "600176.SH", "2026-11-27T09:33:00") == "fired"
    ev = conn.execute("SELECT wake_reason FROM market_wake_event WHERE symbol='600176.SH'").fetchone()
    assert ev and ev[0] == "VOLUME_DRYUP"
    for t in ("09:31:00", "09:32:00", "09:33:00"):
        conn.execute("INSERT INTO minute_bar(symbol,source,bar_end_ts,open,high,low,"
                     "close,volume,is_final) VALUES('600176.SH','akshare_forward',?,"
                     "'10','10.2','9.9','10.1',900,1)", (f"2026-11-28T{t}",))
    conn.execute("DELETE FROM market_wake_event")
    conn.execute("DELETE FROM audit_log WHERE action IN ('watcher_quiet','volume_dryup')")
    assert mf.watcher_tick(conn, "600176.SH", "2026-11-28T09:33:00") == "quiet"
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='watcher_quiet'").fetchone()[0] == 1
    mf.watcher_tick(conn, "600176.SH", "2026-11-28T09:34:00")
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='watcher_quiet'").fetchone()[0] == 1


def test_recent_spike():
    pass  # 夹具级覆盖见沙箱驱动；此处单测阈值函数


def test_recent_spike_threshold(conn):
    for i in range(6):
        d = f"2026-12-{i+1:02d}"
        conn.execute("INSERT INTO minute_bar(symbol,source,bar_end_ts,open,high,low,"
                     "close,volume,is_final) VALUES('600176.SH','akshare_daily',?,"
                     "'10','10.5','9.8',?,1000,1)", (d + "T15:00:00", 10 if i < 5 else 14))
    assert nightly_screen._recent_spike(conn, "600176.SH") is True
