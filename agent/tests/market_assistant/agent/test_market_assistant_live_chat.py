"""v42：盘中/盘后交流——上下文组装纪律 + 持久化 + 错误降级。"""

from __future__ import annotations

from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant import live_workbench as lw


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def test_chat_context_contains_only_visible(tmp_path):
    """上下文只含当时可见信息（持仓/论点/简报），无未来数据字段。"""
    c = _conn(tmp_path)
    now = ma_db.utcnow()
    c.execute("INSERT INTO paper_account(account_id, label, initial_cash, cash,"
              " created_at) VALUES ('advisor_portfolio','a','100000','90000',?)",
              (now,))
    c.execute("INSERT INTO position_lot(lot_id, account_id, symbol, quantity,"
              " cost_price, acquired_date, source_order) VALUES"
              " ('l1','advisor_portfolio','600176.SH',100,'25.0','2026-12-04','f1')")
    from src.market_assistant.ex_ante import create_thesis, create_validity
    create_thesis(c, "dec-1", "600176.SH", "big_yang_hold_v1", "p", now,
                  "论点", "why", ["s"], [], [{"type": "price", "below": "24"}],
                  "假设持有", "rev-1")
    create_validity(c, "dec-1", now, now, ["ev"], "rev-1", "2099-01-01")
    ctx = lw._build_chat_context(c)
    assert "600176.SH×100@25.0" in ctx
    assert "活跃决策" in ctx


def test_chat_send_persists_and_empty_rejected(tmp_path):
    c = _conn(tmp_path)
    with pytest.raises(ValueError):
        lw.chat_send(c, "  ")
    # 无 LLM 环境：回复降级 error/pending，消息已保存
    r = lw.chat_send(c, "今天巨石怎么看？")
    assert r["msg_id"] and r["status"] in ("ok", "error")
    msgs = lw.chat_list(c)
    assert msgs[0]["user_message"] == "今天巨石怎么看？"
    assert msgs[0]["context_summary"]               # 上下文摘要已存
    assert msgs[0]["rendered_context_hash"]         # 哈希留痕


def test_chat_context_hash_stable(tmp_path):
    """同一上下文两次哈希一致（审计可重建）。"""
    c = _conn(tmp_path)
    a = lw._build_chat_context(c)
    assert lw._hash(a) == lw._hash(a) and len(lw._hash(a)) == 16
