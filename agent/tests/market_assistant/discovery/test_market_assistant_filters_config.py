"""v59：发现层过滤词表外置 config/discovery_filters.json + mtime 热重载。"""

import json
import time

from src.market_assistant import discovery


def test_filters_file_and_hot_reload(tmp_path, monkeypatch):
    p = tmp_path / "filters.json"
    p.write_text(json.dumps({"finance_keywords": ["量子", "芯片"],
                             "block_keywords": ["娱乐", "明星"]}), encoding="utf-8")
    monkeypatch.setattr(discovery, "_FILTERS_PATH", str(p))
    discovery._filters_cache.update(mtime=0.0, data=None)

    assert discovery.is_relevant("量子计算突破") is True
    assert discovery.is_relevant("某明星结婚") is False
    assert discovery.is_blocked("娱乐八卦") is True

    time.sleep(0.02)                       # 确保 mtime 变化
    p.write_text(json.dumps({"finance_keywords": ["半导体"],
                             "block_keywords": []}), encoding="utf-8")
    assert discovery.is_relevant("量子计算突破") is False     # 热重载生效
    assert discovery.is_relevant("半导体设备涨价") is True
    assert discovery.is_blocked("娱乐八卦") is False
