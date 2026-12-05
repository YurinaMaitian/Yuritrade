"""SOC/RUM 验收：查询包别名发现、用户转发入口、市场反应与事实状态分离。"""
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.social import (
    QueryPack, save_pack, match_symbol, ForwardedRumor, ingest_forwarded,
    record_market_reaction, rumor_to_synthetic,
)
from src.market_assistant.synthetic import plan_events, due_events


@pytest.fixture
def conn(tmp_path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    yield c
    c.close()


# SOC-001：只有产品名也能发现标的
def test_soc001_alias_match(conn):
    save_pack(conn, QueryPack(pack_id="p1", symbol="600176.SH",
                              terms=["中国巨石", "巨石集团", "玻璃纤维", "风电纱", "600176"],
                              valid_from="2026-01-01", reviewed_by="u"))
    assert match_symbol(conn, "风电纱最近涨价了") == "600176.SH"
    assert match_symbol(conn, "巨石集团停产") == "600176.SH"
    assert match_symbol(conn, "宁德时代麒麟电池") is None


# SOC-004：用户转发 → unverified 传闻
def test_soc004_forwarded_rumor(conn):
    case_id = ingest_forwarded(conn, ForwardedRumor(
        text="听说巨石九江基地停了", source_url="http://x.com/post/1",
        platform="user_forward", published_at="2026-12-04T20:00:00+08:00"))
    row = conn.execute("SELECT * FROM rumor_case WHERE case_id=?", (case_id,)).fetchone()
    assert row["fact_status"] == "unverified"
    assert row["market_reaction"] == "none"
    assert row["earliest_known_at"] == "2026-12-04T20:00:00+08:00"
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='rumor_forwarded'").fetchone()[0] == 1


# RUM-002：量反应只更新 market_reaction，事实状态不动
def test_rum002_reaction_does_not_confirm(conn):
    case_id = ingest_forwarded(conn, ForwardedRumor(text="传闻巨石订单被砍"))
    record_market_reaction(conn, case_id, "volume", "2026-12-04T14:00:00+08:00")
    row = conn.execute("SELECT * FROM rumor_case WHERE case_id=?", (case_id,)).fetchone()
    assert row["market_reaction"] == "volume"
    assert row["fact_status"] == "unverified"   # 关键：量只能证明市场反应，不能证明事实


# 冻结真实传闻 → 模拟实验室合成事件（信息源扩展通路）
def test_frozen_rumor_to_synthetic(conn):
    save_pack(conn, QueryPack(pack_id="p1", symbol="600176.SH",
                              terms=["巨石"], valid_from="2026-01-01"))
    case_id = ingest_forwarded(conn, ForwardedRumor(
        text="巨石产线起火", published_at="2026-11-26T09:00:00+08:00"))
    case = dict(conn.execute("SELECT * FROM rumor_case WHERE case_id=?", (case_id,)).fetchone())
    ev = rumor_to_synthetic(case, "2026-11-26T09:05:00+08:00")
    assert ev.kind == "rumor" and ev.symbol == "600176.SH"
    assert "巨石产线起火" in ev.payload["content"]
    plan_events(conn, "run-x", [ev])
    released = due_events(conn, "run-x", "2026-11-26T09:06:00+08:00")
    assert len(released) == 1
