"""RSSHub 收评/快讯源验证（v102 交接件，2026-12-08）。

RSSHub 自部署后跑本脚本验证 cls 路由是否恢复收评类内容（背景：财联社旧接口
全网下线，/cls/telegraph 曾有 404 先例——部署≠恢复，必须实测）。

用法（服务器，RSSHub 起在 1200 端口后）：
    RSSHUB_BASE=http://127.0.0.1:1200 venv/bin/python -m agent.src.market_assistant.scripts.rsshub_probe
输出每路由条数+首条标题；判定标准见文件尾注释。
"""
from __future__ import annotations

import os
import sys
import urllib.request
import json

BASE = os.environ.get("RSSHUB_BASE", "http://127.0.0.1:1200")
ROUTES = [
    ("/cls/telegraph", "财联社电报"),
    ("/eastmoney/report/strategyreport", "东财策略报告（收评类替代）"),
    ("/cls/hotlist", "财联社热门"),
]


def probe(base: str = BASE) -> dict:
    out = {}
    for path, name in ROUTES:
        url = base.rstrip("/") + path
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
            # RSS XML 粗解析：<item> 数 + 首个 <title>
            items = body.count("<item>")
            import re
            m = re.search(r"<title>([^<]{4,80})</title>", body)
            out[path] = {"name": name, "items": items, "sample": (m.group(1) if m else "")[:60]}
        except Exception as exc:
            out[path] = {"name": name, "error": f"{type(exc).__name__}: {str(exc)[:100]}"}
    return out


if __name__ == "__main__":
    r = probe()
    for path, info in r.items():
        print(f"{info['name']} {path}: {info.get('items', info.get('error'))} 条 | {info.get('sample', '')}")
    print("\n# 判定：cls/telegraph ≥5 条且含收评/电报类标题 = 恢复可用；")
    print("# 全路由不可用 → 维持现状（东财 11 栏目已覆盖电报类），收评类标记覆盖缺口即可")
