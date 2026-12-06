"""L2 快媒体源（规格 v5 §4.1 L2 分层 / §5.6.2 第 3 级公开访问）。

双源轮询，盘中自动刷新——解决"自己去 App 刷快讯来不及"的问题：
- 同花顺快讯  http://news.10jqka.com.cn/today_list/index_{page}.shtml
- 财联社电报  https://www.cls.cn/nodeapi/telegraphList（公开 JSON）

合规纪律与发现层同一套：结果入 discovery_item（adapter_id='l2_flash'），
仍标 unverified、不增事实来源数（SRC-006）；但来源分级标 L2
（source_trust=0.6 研究配置）——与热榜（L3=0.2）的本质区别：
快媒体是可追溯的新闻报道，热榜只是话题热度。
追溯官方原文后回填 official_event_id 才升级事实状态。

环境变量：
    FLASH_POLL_INTERVAL  轮询间隔秒（默认 30；先跑 probe 实测再调）
    FLASH_SOURCES        逗号分隔启用源，默认 ths,cls
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import urllib.request
import uuid
from typing import Callable, Optional

ADAPTER = "l2_flash"
VERSION = "0.1.0"
_UA = {"User-Agent": "Mozilla/5.0 (market-assistant research; contact user)"}

THS_URL = "http://news.10jqka.com.cn/today_list/index_{page}.shtml"
CLS_URL = ("https://www.cls.cn/nodeapi/telegraphList?app=CailianpressWeb"
           "&category=&lastTime={ts}&os=web&refresh_type=1&rn=20&sv=7.5.5")


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers=_UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read()
    # 中文财经站常见 GBK/GB2312 编码：先试 UTF-8，乱码则回落 gb18030
    # （gb18030 兼容 GBK/GB2312，是国标全集）
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gb18030", errors="replace")


def fetch_ths_flash(fetch: Callable[[str], str] = _get,
                    pages: int = 1) -> list[dict]:
    """同花顺快讯列表页 → [{id,title,url,ts,source}]。"""
    out = []
    last_exc = None
    for p in range(1, pages + 1):
        try:
            html = fetch(THS_URL.format(page=p))
        except Exception as exc:
            last_exc = exc
            break
        # 列表项：<a href="...">标题</a> + 后方时间戳
        for m in re.finditer(
                r'<a[^>]+href="(https?://news\.10jqka\.com\.cn/\d+/[\w]+\.shtml)"[^>]*>([^<]{8,120})</a>',
                html):
            url, title = m.group(1), m.group(2).strip()
            tm = re.search(r'(\d{2}:\d{2})', html[m.end():m.end()+200])
            out.append({"id": hashlib.sha1(url.encode()).hexdigest()[:16],
                        "title": title, "url": url,
                        "ts": tm.group(1) if tm else None,
                        "source": "同花顺快讯"})
    if last_exc is not None and not out:
        raise last_exc             # 整源失败上抛，供 poll 计 error（SRC-008）
    return out[:40]


def fetch_cls_telegraph(fetch: Callable[[str], str] = _get,
                        last_ts: str = "") -> list[dict]:
    """财联社电报公开接口 → [{id,title,url,ts,source}]。"""
    try:
        payload = json.loads(fetch(CLS_URL.format(ts=last_ts)))
    except Exception:
        return []
    out = []
    data = payload.get("data") or {}
    for it in data.get("roll_data") or []:
        title = re.sub(r"<[^>]+>", "", str(it.get("title") or it.get("content") or ""))[:150]
        if not title:
            continue
        out.append({"id": str(it.get("id") or
                              hashlib.sha1(title.encode()).hexdigest()[:16]),
                    "title": title,
                    "url": it.get("shareurl") or it.get("share_url"),
                    "ts": it.get("ctime"),
                    "source": "财联社电报"})
    return out[:40]


FETCHERS = {"ths": fetch_ths_flash, "cls": fetch_cls_telegraph}


def poll_flash(conn: sqlite3.Connection,
               fetch: Optional[Callable[[str], str]] = None,
               sources: Optional[tuple[str, ...]] = None,
               **kwargs) -> dict:
    """轮询启用的快媒体源 → 归一入 discovery_item（幂等，L2 分级标记）。

    返回 {source: {"new": n, "seen": m, "error": k}}。
    """
    from .db import utcnow
    enabled = sources or tuple(
        s.strip() for s in os.environ.get("FLASH_SOURCES", "ths,cls").split(",")
        if s.strip())
    stats = {}
    now = utcnow()
    for name in enabled:
        fn = FETCHERS.get(name)
        if fn is None:
            continue
        s = {"new": 0, "seen": 0, "error": 0}
        try:
            items = fn(**kwargs) if fetch is None else fn(fetch=fetch, **kwargs)
        except Exception:
            s["error"] += 1
            stats[name] = s
            continue
        from .discovery import is_blocked
        for it in items:
            if not it.get("title"):
                continue
            from .discovery import is_relevant
            if is_blocked(it["title"]) or not is_relevant(it["title"]):
                s["blocked"] = s.get("blocked", 0) + 1   # v47 双过滤
                continue
            sid = f"{name}:{it['id']}"
            raw = json.dumps(it, sort_keys=True, ensure_ascii=False)
            h = hashlib.sha256(raw.encode()).hexdigest()
            dup = conn.execute(
                "SELECT 1 FROM discovery_item WHERE adapter_id=? AND"
                " source_item_id=?", (ADAPTER, sid)).fetchone()
            if dup:
                s["seen"] += 1
                continue
            conn.execute(
                "INSERT INTO discovery_item(discovery_id, adapter_id,"
                " adapter_version, route_id, source_item_id, canonical_url,"
                " title, raw_payload_hash, source_published_at, first_seen_at,"
                " retrieved_at, fact_status, coverage_flags)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), ADAPTER, VERSION, name, sid,
                 it.get("url"), it["title"][:200], h,
                 it.get("ts"), now, now, "unverified",
                 json.dumps({"tier": "L2", "source_name": it.get("source")},
                            ensure_ascii=False)))
            s["new"] += 1
        conn.commit()
        stats[name] = s
    return stats
