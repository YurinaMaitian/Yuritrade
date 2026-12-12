"""v54 采集韧性测试：ETF 负缓存跳过 + 审计永不抛异常。

背景（2026-12-07 09:50 生产事故）：collect 服务对 ETF 515880 轮询 cninfo，
orgId 解析抛 RuntimeError（预期内）→ 异常处理路径 audit() 撞 >30s 长事务锁
→ 进程退出 → systemd 重启循环×99。本批修复三层：cninfo 负缓存、
audit 重试+降级、live_collector 最后防线。
"""

import json
import sqlite3

import pytest

from src.market_assistant.adapters import cninfo
from src.market_assistant.db import audit, open_db
from src.market_assistant import live_collector as lc

ORG_JSON = json.dumps({"stockList": [{"code": "600176", "orgId": "org-1"}]}).encode()


def test_org_id_negative_cache():
    cninfo._ORG_CACHE.clear()
    cninfo._ORG_MISSING.clear()
    fetcher = lambda url, form=None: ORG_JSON
    assert cninfo.resolve_org_id("600176", fetcher) == "org-1"
    with pytest.raises(RuntimeError):
        cninfo.resolve_org_id("515880", fetcher)     # ETF：首次抛错并缓存
    calls = []

    def counting(url, form=None):
        calls.append(url)
        return ORG_JSON

    with pytest.raises(RuntimeError):
        cninfo.resolve_org_id("515880", counting)
    assert calls == []                                # 负缓存：不再重拉证券列表


def test_audit_degrades_under_lock(tmp_path, monkeypatch, capsys):
    holder = open_db(tmp_path / "x.db")               # 建表
    holder.execute("BEGIN EXCLUSIVE")                 # 持锁
    audited = sqlite3.connect(str(tmp_path / "x.db"), timeout=1)  # 短超时加速测试
    monkeypatch.setattr(lc.time, "sleep", lambda s: None)
    audit(audited, "probe_under_lock", actor="test")  # 不得抛异常
    assert "audit-degraded" in capsys.readouterr().err
    holder.commit()


def test_safe_audit_never_raises(monkeypatch):
    monkeypatch.setattr(lc, "audit", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db gone")))
    lc._safe_audit(None, "probe", actor="test")       # 最后防线：绝不向上抛
