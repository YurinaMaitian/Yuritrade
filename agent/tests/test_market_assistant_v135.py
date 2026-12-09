"""v135 回归：对话即审核（关系 proposed→active/rejected）。"""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_assistant import db as madb, relations_m, trader_ask


class _O:
    ok = True


class _Az:
    def analyze(self, purpose, prompt, schema=None):
        o = _O()
        o.structured = {"answer": "x"}
        return o


@pytest.fixture
def conn(tmp_path):
    return madb.open_db(tmp_path / "t.db")


def test_review_flow(conn):
    rid = relations_m.propose_relation(conn, "A", "upstream", "B", product="p",
                                       actor="event_card")
    rid2 = relations_m.propose_relation(conn, "C", "peer", "D", actor="user")
    out = trader_ask.ask(conn, _Az(), "待审关系")
    assert "A" in out["answer"] and "C" in out["answer"]
    out2 = trader_ask.ask(conn, _Az(), f"审核通过 {rid}")
    assert "已通过" in out2["answer"]
    assert conn.execute("SELECT status FROM relation WHERE relation_id=?",
                        (rid,)).fetchone()["status"] == "active"
    assert "B(upstream:p)" in relations_m.relations_line(conn, "A")
    out3 = trader_ask.ask(conn, _Az(), f"审核拒绝 {rid2}")
    assert "已拒绝" in out3["answer"]
    out4 = trader_ask.ask(conn, _Az(), f"审核通过 {rid}")
    assert "不在待审状态" in out4["answer"]
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='relation_active'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='relation_rejected'").fetchone()[0] == 1
