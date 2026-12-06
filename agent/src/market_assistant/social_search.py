"""社交/视频平台实体检索（规格 §5.6.2 第 3 级"平台允许的公开访问"）。

三个公开端点，全部无登录、无反爬对抗；被封即降级披露（SRC-008）：
- 雪球  https://xueqiu.com/k?q={q}           搜索页（最佳努力解析）
- 股吧  https://searchapi.eastmoney.com/api/suggest/get?input={q}&type=14  公开 JSON
- B站   https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword={q}

纪律（与发现层同一套）：结果一律 unverified、重复命中只计传播、
内容寻址哈希入 discovery_item（adapter_id='social'，route_id=
'{platform}:{query}'），不增事实来源数（SRC-006）。

环境变量：SOCIAL_SEARCH_INTERVAL（每平台查询间隔秒，默认 2.0）
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import urllib.parse
import urllib.request
import uuid
from typing import Callable, Optional

ADAPTER = "social"
VERSION = "0.1.0"

_UA = {"User-Agent": "Mozilla/5.0 (market-assistant research; contact user)"}


def _http_get(url: str) -> str:
    req = urllib.request.Request(url, headers=_UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read().decode("utf-8", errors="replace")


def search_xueqiu(query: str, fetch: Callable[[str], str] = _http_get) -> list[dict]:
    """雪球搜索页 → [{id,title,url,extra}]。HTML 最佳努力解析，失败返回 []。"""
    html = fetch("https://xueqiu.com/k?q=" + urllib.parse.quote(query))
    out = []
    # 搜索页内嵌 JSON：stock/status 条目
    for m in re.finditer(r'"target":"(?:stock|status)","title":"(.*?)","(?:link|url)":"(.*?)"', html):
        title = m.group(1).encode().decode("unicode_escape", errors="replace")
        url = m.group(2).replace("\\/", "/")
        out.append({"id": hashlib.sha1(url.encode()).hexdigest()[:16],
                    "title": re.sub(r"<[^>]+>", "", title).strip(),
                    "url": "https://xueqiu.com" + url if url.startswith("/") else url,
                    "extra": {"platform": "xueqiu"}})
    if not out:  # 退而求其次：抓所有外链标题
        for m in re.finditer(r'<a[^>]+href="(/\d{8,}/\d+)"[^>]*>(.*?)</a>', html):
            title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
            if title:
                out.append({"id": hashlib.sha1(m.group(1).encode()).hexdigest()[:16],
                            "title": title[:120], "url": "https://xueqiu.com" + m.group(1),
                            "extra": {"platform": "xueqiu"}})
    return out[:30]


def search_guba(query: str, fetch: Callable[[str], str] = _http_get) -> list[dict]:
    """东财股吧搜索（公开 JSON suggest 接口，type=14 帖子）。"""
    url = ("https://searchapi.eastmoney.com/api/suggest/get?input="
           + urllib.parse.quote(query) + "&type=14&token=&count=30")
    try:
        payload = json.loads(fetch(url))
    except Exception:
        return []
    out = []
    for it in payload.get("QuotationCodeTable", {}).get("Data", []) or []:
        out.append({"id": str(it.get("Code") or it.get("MktNum") or
                              hashlib.sha1(str(it).encode()).hexdigest()[:16]),
                    "title": str(it.get("Name") or it.get("SecurityShortName") or "")[:120],
                    "url": it.get("Url") or it.get("ArtUrl"),
                    "extra": {"platform": "guba"}})
    if not out:  # 部分版本字段名不同
        data = payload.get("Data") or payload.get("data") or []
        if isinstance(data, list):
            for it in data[:30]:
                if isinstance(it, dict):
                    out.append({"id": str(it.get("code") or it.get("id") or
                                          hashlib.sha1(str(it).encode()).hexdigest()[:16]),
                                "title": str(it.get("name") or it.get("title") or "")[:120],
                                "url": it.get("url") or it.get("art_url"),
                                "extra": {"platform": "guba"}})
    return out


def search_bilibili(query: str, fetch: Callable[[str], str] = _http_get) -> list[dict]:
    """B 站视频搜索（公开 web 接口；无 cookie 可能被风控，失败返回 [] 并披露）。"""
    url = ("https://api.bilibili.com/x/web-interface/search/type?search_type=video"
           "&keyword=" + urllib.parse.quote(query) + "&page=1")
    try:
        payload = json.loads(fetch(url))
    except Exception:
        return []
    out = []
    for it in (payload.get("data") or {}).get("result") or []:
        title = re.sub(r"<[^>]+>", "", str(it.get("title") or ""))[:120]
        out.append({"id": str(it.get("bvid") or it.get("id") or ""),
                    "title": title,
                    "url": ("https://www.bilibili.com/video/" + it["bvid"]) if it.get("bvid") else None,
                    "extra": {"platform": "bilibili",
                              "author": it.get("author"),
                              "play": it.get("play")}})
    return out[:30]


SEARCHERS = {"xueqiu": search_xueqiu, "guba": search_guba, "bilibili": search_bilibili}


def run_entity_search(conn: sqlite3.Connection, terms: list[str],
                      platforms: tuple[str, ...] = ("xueqiu", "guba", "bilibili"),
                      fetch: Optional[Callable[[str], str]] = None,
                      interval: Optional[float] = None) -> dict:
    """按词库跑全部平台 → 归一入 discovery_item（幂等，重复只计传播）。

    fetch 可注入（测试/fixture）；真实路径每平台查询间隔限速
    （SOCIAL_SEARCH_INTERVAL，默认 2s）。返回 {platform: {new, seen, error}}。
    """
    import time as _time
    from .db import utcnow
    from .discovery import _items_of  # noqa: F401  (一致性引用)
    gap = interval if interval is not None else float(os.environ.get("SOCIAL_SEARCH_INTERVAL", "2"))
    stats = {}
    now = utcnow()
    for platform in platforms:
        fn = SEARCHERS.get(platform)
        if fn is None:
            continue
        s = {"new": 0, "seen": 0, "error": 0}
        for term in terms:
            try:
                items = fn(term) if fetch is None else fn(term, fetch=fetch)
            except Exception:
                s["error"] += 1
                continue                       # 单查询失败隔离（SRC-008）
            for it in items:
                if not it.get("title"):
                    continue
                seed = str(it.get("url") or it["title"] or it["id"])
                sid = f"{platform}:{it['id'] or hashlib.sha1(seed.encode()).hexdigest()[:16]}"
                raw = json.dumps(it, sort_keys=True, ensure_ascii=False)
                h = hashlib.sha256(raw.encode()).hexdigest()
                dup = conn.execute(
                    "SELECT 1 FROM discovery_item WHERE adapter_id=? AND"
                    " source_item_id=?", (ADAPTER, sid)).fetchone()
                if dup:
                    s["seen"] += 1
                    continue                   # SRC-006：重复只计传播
                conn.execute(
                    "INSERT INTO discovery_item(discovery_id, adapter_id,"
                    " adapter_version, route_id, source_item_id, canonical_url,"
                    " title, raw_payload_hash, first_seen_at, retrieved_at,"
                    " fact_status, coverage_flags) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (str(uuid.uuid4()), ADAPTER, VERSION, f"{platform}:{term}",
                     sid, it.get("url"), it["title"][:200], h, now, now,
                     "unverified", json.dumps({"platform": platform,
                                             "query": term}, ensure_ascii=False)))
                s["new"] += 1
            if fetch is None:
                _time.sleep(gap)
        conn.commit()
        stats[platform] = s
    return stats
