"""v126 回归：legacy env 名 → 新绑定名兜底（client 层）。"""
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _FakeMsg:
    content = '{"summary": "x"}'


class _FakeChat:
    def __init__(self, **kw):
        self.model = kw.get("model")

    def invoke(self, p):
        return _FakeMsg()


@pytest.fixture
def fake_lc(monkeypatch):
    mod = types.ModuleType("langchain_openai")
    mod.ChatOpenAI = _FakeChat
    monkeypatch.setitem(sys.modules, "langchain_openai", mod)
    import importlib
    import market_assistant.llm.client as cl_mod
    importlib.reload(cl_mod)
    return cl_mod


def test_legacy_env_falls_back_to_worker_name(fake_lc, monkeypatch):
    monkeypatch.delenv("CHEAP_MODEL", raising=False)
    monkeypatch.setenv("CHEAP_WORKER_MODEL", "fake-model-x")
    cf = fake_lc.openai_compatible_client()
    out, _ = cf("CHEAP_MODEL", "p", 100)
    assert out == {"summary": "x"}


def test_both_unset_still_raises(fake_lc, monkeypatch):
    monkeypatch.delenv("CHEAP_MODEL", raising=False)
    monkeypatch.delenv("CHEAP_WORKER_MODEL", raising=False)
    cf = fake_lc.openai_compatible_client()
    with pytest.raises(RuntimeError):
        cf("CHEAP_MODEL", "p", 100)


def test_direct_env_name_untouched(fake_lc, monkeypatch):
    monkeypatch.setenv("CHEAP_WORKER_MODEL", "fake-model-y")
    cf = fake_lc.openai_compatible_client()
    out, _ = cf("CHEAP_WORKER_MODEL", "p", 100)
    assert out == {"summary": "x"}
