"""v127 回归：Analyzer max_output_tokens 默认读 env。"""
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from market_assistant.llm.analyzer import Analyzer


def test_env_override_default(monkeypatch):
    monkeypatch.setenv("MA_LLM_MAX_OUTPUT_TOKENS", "5000")
    assert Analyzer(sqlite3.connect(":memory:")).max_output_tokens == 5000


def test_env_absent_falls_back_1200(monkeypatch):
    monkeypatch.delenv("MA_LLM_MAX_OUTPUT_TOKENS", raising=False)
    assert Analyzer(sqlite3.connect(":memory:")).max_output_tokens == 1200


def test_explicit_param_wins(monkeypatch):
    monkeypatch.setenv("MA_LLM_MAX_OUTPUT_TOKENS", "5000")
    assert Analyzer(sqlite3.connect(":memory:"), max_output_tokens=800).max_output_tokens == 800
