"""v132 回归：板块映射 / 环境行 / 关系登记通道。"""
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_fwd = types.ModuleType("market_assistant.forward")
_fwd._strategy_inputs = lambda conn, day, syms: ({}, {})
sys.modules.setdefault("market_assistant.forward", _fwd)

import pandas as pd

from market_assistant import relations_m, trader_ask
from market_assistant.scripts.universe_seed import CREATE_INSTRUMENT, ensure_sector_column
from market_assistant.scripts import universe_sector


@pytest.fixture
def conn(tmp_path):
    import sqlite3
    c = sqlite3.connect(tmp_path / "t.db")
    c.row_factory = sqlite3.Row
    c.executescript(CREATE_INSTRUMENT)
    c.executescript("""CREATE TABLE minute_bar(symbol TEXT NOT NULL, source TEXT NOT NULL,
 bar_end_ts TEXT NOT NULL, open TEXT, high TEXT, low TEXT, close TEXT, volume INTEGER NOT NULL,
 amount TEXT, price_caliber TEXT NOT NULL DEFAULT 'raw', is_final INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY(symbol,source,bar_end_ts));""")
    ensure_sector_column(c)
    for sym, c6, nm in [("600176.SH", "600176", "中国巨石"),
                        ("600183.SH", "600183", "生益科技")]:
        c.execute("INSERT INTO instrument(symbol,code6,name,exchange,is_etf,is_st,list_status)"
                  " VALUES(?,?,?,?,0,0,'L')", (sym, c6, nm, "SH"))
    c.commit()
    return c


def test_sector_fill_with_stub_akshare(conn, monkeypatch):
    class _AK:
        @staticmethod
        def stock_board_industry_name_em():
            return pd.DataFrame({"板块名称": ["建材"], "板块代码": ["BK0476"]})

        @staticmethod
        def stock_board_industry_cons_em(symbol):
            return pd.DataFrame({"代码": ["600176"]})
    monkeypatch.setitem(sys.modules, "akshare", _AK())
    out = universe_sector.fill_sectors(conn, pause=0, progress=lambda x: None)
    assert out.get("updated") == 1
    assert conn.execute("SELECT sector FROM instrument WHERE symbol='600176.SH'").fetchone()["sector"] == "建材"


def test_env_line(conn):
    conn.execute("INSERT INTO instrument(symbol,code6,name,exchange,is_etf,is_st,list_status,sector)"
                 " VALUES('600176.SH','600176','中国巨石','SH',0,0,'L','建材')")
    for d, cl in [("2026-12-07", "1"), ("2026-12-08", "2")]:
        conn.execute("INSERT INTO minute_bar(symbol,source,bar_end_ts,open,high,low,close,volume,is_final)"
                     " VALUES('399006.SZ','idx',?,'2','2','2',?,5000,1)", (d + "T15:00:00", cl))
    for i in range(6):
        d = f"2026-12-{i+1:02d}"
        conn.execute("INSERT INTO minute_bar(symbol,source,bar_end_ts,open,high,low,close,volume,is_final)"
                     " VALUES('600176.SH','akshare_daily',?,'10','10.5','9.8',?,1000,1)",
                     (d + "T15:00:00", 10 + i * 0.5))
    conn.commit()
    line = trader_ask._env_line(conn, "600176.SH")
    assert "创业板指 今日+100.0%" in line and "所属板块：建材" in line


def test_relation_register_and_status_gate(conn):
    rid = relations_m.propose_relation(conn, "600183.SH", "upstream", "600176.SH",
                                         product="电子布", actor="user")
    assert rid.startswith("rel_")
    assert relations_m.relations_line(conn, "600183.SH") == ""   # proposed 不注入
    conn.execute("UPDATE relation SET status='active'")
    assert "600176.SH(upstream:电子布)" in relations_m.relations_line(conn, "600183.SH")

    class _O:
        ok = True

    class _Az:
        def analyze(self, purpose, prompt, schema=None):
            o = _O()
            o.structured = {"from_symbol": "600183.SH", "relation_type": "upstream",
                            "to_symbol": "600176.SH", "product": "电子布", "confidence": "高"}
            return o

    out = trader_ask.ask(conn, _Az(), "登记关系：生益科技的上游是中国巨石，产品是电子布")
    assert "已登记关系" in out["answer"] and "proposed" in out["answer"]
