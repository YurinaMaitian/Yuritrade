"""v153 回归：对话确认成交 + 持仓护栏（正主表 real_trade）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_assistant import db as madb, live_review, real_account, trader_ask


class _O:
    ok = True


class _Az:
    def analyze(self, purpose, prompt, schema=None):
        self.last_prompt = prompt
        o = _O()
        o.structured = {"answer": "x"}
        return o


def test_confirm_fill_by_dialog(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    ref = "qq-" + __import__("uuid").uuid4().hex[:8]
    assert real_account.insert_trade(c, ref, "600176.SH", "buy", 100, "10.2", "2026-12-09")
    r1 = trader_ask.ask(c, _Az(), f"确认成交 {ref}")
    assert "已确认入账" in r1["answer"]
    r2 = trader_ask.ask(c, _Az(), f"确认成交 {ref}")
    assert "不在待确认状态" in r2["answer"]


def test_persona_in_chat_prompt(tmp_path):
    c = madb.open_db(tmp_path / "t.db")
    az = _Az()
    trader_ask.ask(c, az, "今天大盘怎么样")
    assert "投顾助手" in az.last_prompt
