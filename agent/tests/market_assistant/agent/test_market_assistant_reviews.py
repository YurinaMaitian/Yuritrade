"""§15 复盘四表 + 复盘包导出验收。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant import reviews as rv


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def test_four_tables_separate_and_append_only(tmp_path):
    """四表分开保存；同类记录追加不覆盖。"""
    c = _conn(tmp_path)
    rv.save_premarket_plan(c, "2026-12-04", ["600176.SH"],
                           [{"symbol": "600176.SH", "condition": "放量突破前高",
                             "invalid_if": "跌回区间"}],
                           [{"symbol": "600176.SH", "condition": "公告澄清"}])
    rv.save_intraday_decision(c, "2026-12-04", "600176.SH", "buy",
                              {"signal": "sig-1", "price": "12.5"},
                              signal_id="sig-1", order_id="ord-1")
    rv.save_intraday_decision(c, "2026-12-04", "600176.SH", "hold",
                              {"reason": "TTL 内未成交"})
    rv.save_postmarket_review(c, "2026-12-04",
                              [{"planned": "突破买入", "actual": "未触发"}],
                              [{"order_id": "ord-1", "status": "filled",
                                "fee": "5.0"}],
                              account_compare={"baseline": "0.1%",
                                               "tech_only": "0.2%",
                                               "event": "0.15%"},
                              next_day_plan="观察澄清公告")
    rv.save_user_note(c, "2026-12-04", "我觉得量能不足", source="user")
    rv.save_user_note(c, "2026-12-04", "某大V看多", source="social_opinion")
    # 追加第二条盘后复盘：旧记录不被覆盖
    rv.save_postmarket_review(c, "2026-12-04", [{"planned": "x", "actual": "y"}],
                              [], next_day_plan="修订版")
    assert c.execute("SELECT COUNT(*) FROM premarket_plan").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM intraday_decision").fetchone()[0] == 2
    assert c.execute("SELECT COUNT(*) FROM postmarket_review").fetchone()[0] == 2
    assert c.execute("SELECT COUNT(*) FROM user_note").fetchone()[0] == 2


def test_intraday_action_whitelist(tmp_path):
    c = _conn(tmp_path)
    with pytest.raises(ValueError):
        rv.save_intraday_decision(c, "2026-12-04", "X", "panic_sell", {})


def test_user_note_source_whitelist(tmp_path):
    c = _conn(tmp_path)
    with pytest.raises(ValueError):
        rv.save_user_note(c, "2026-12-04", "x", source="official")


def test_export_package_seven_sections_no_fabrication(tmp_path):
    """导出必含 §15 七节；缺项显式标注，不编造。"""
    c = _conn(tmp_path)
    rv.save_premarket_plan(c, "2026-12-04", ["600176.SH"], [], [])
    rv.save_intraday_decision(c, "2026-12-04", "600176.SH", "observe",
                              {"signal": "sig-9"})
    rv.save_postmarket_review(c, "2026-12-04",
                              [{"planned": "突破买入", "actual": "未触发",
                                "reason": "量比不足"}],
                              [{"order_id": "ord-1", "status": "no_fill",
                                "reason": "entry_zone_not_touched"}],
                              infra_issues=["采集延迟 8s"],
                              next_day_plan="继续观察")
    md = rv.export_review_package(c, "2026-12-04")
    for sec in ("盘前计划与实际信号", "成交、未成交", "基准、技术-only",
                "政策、财报和公司事件", "采集延迟", "真实成交与系统建议",
                "用户意见"):
        assert sec in md, sec
    # 缺项标注
    assert "缺：未运行对照账户" in md
    assert "缺：event_followup" in md
    # 已有内容带出
    assert "entry_zone_not_touched" in md
    assert "采集延迟 8s" in md
    assert "次日计划" in md


def test_export_package_user_opinions_tagged(tmp_path):
    """第三方解读必须带未核实标签。"""
    c = _conn(tmp_path)
    rv.save_user_note(c, "2026-12-04", "用户自己的观点")
    rv.save_user_note(c, "2026-12-04", "某大V观点", source="social_opinion")
    md = rv.export_review_package(c, "2026-12-04")
    assert "[用户] 用户自己的观点" in md
    assert "[第三方解读(未核实)] 某大V观点" in md
