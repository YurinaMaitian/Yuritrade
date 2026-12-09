"""v134 回归：三角色体检 + legacy env 对称兜底。"""
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_assistant.scripts import roles_audit


def test_roles_audit_states(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    c = sqlite3.connect(db)
    c.execute("""CREATE TABLE model_benchmark(id INTEGER PRIMARY KEY AUTOINCREMENT,
        role TEXT, model_name TEXT, verdict TEXT, created_at TEXT)""")
    c.execute("INSERT INTO model_benchmark(role,model_name,verdict,created_at)"
              " VALUES('cheap_worker','m1','approved','2026-12-08')")
    c.commit(); c.close()
    monkeypatch.setenv("CHEAP_WORKER_MODEL", "m1")
    monkeypatch.delenv("TRADER_FAST_MODEL", raising=False)
    monkeypatch.delenv("REVIEWER_STRONG_MODEL", raising=False)
    rows = {r["role"]: r for r in roles_audit.audit_roles(str(db))}
    assert rows["cheap_worker"]["ok"] and rows["cheap_worker"]["verdict"] == "approved"
    assert not rows["trader_fast"]["ok"] and rows["trader_fast"]["model"] == "(未配置)"
    assert not rows["reviewer_strong"]["ok"]


def test_legacy_env_fallback(monkeypatch):
    import importlib
    import market_assistant.llm.client as cl_mod
    class _M:
        content = '{"x": 1}'
    class _C:
        def __init__(self, **kw):
            self.m = kw.get("model")
        def invoke(self, p):
            return _M()
    fake = type(sys)("langchain_openai")
    fake.ChatOpenAI = _C
    monkeypatch.setitem(sys.modules, "langchain_openai", fake)
    importlib.reload(cl_mod)
    monkeypatch.delenv("TRADER_FAST_MODEL", raising=False)
    monkeypatch.setenv("TRADER_MODEL", "legacy-trader")
    cf = cl_mod.openai_compatible_client()
    out, _ = cf("TRADER_FAST_MODEL", "p", 100)
    assert out == {"x": 1}
