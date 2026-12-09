"""RSS 一手源适配器（v152，spec §4.8 RSSHub 路线）：政府/央视/部委原文分钟级入池。

数据源二选一（env）：
  RSS_FEEDS="name=url,name=url"                    —— 任意直接 RSS 地址
  RSSHUB_BASE_URL=http://127.0.0.1:1200 + RSSHUB_ROUTES="/cctv/news,/gov/..." —— 自部署 RSSHub
入库走现有管道：discovery_item(adapter_id='rss') → 确定性分诊 → 解读卡/简报全链自动消费。
纪律：频率 RSS_POLL_MINUTES（默认10）；故障隔离（单源失败不阻塞）；内容哈希幂等。"""
import hashlib
import json
import os
import sqlite3
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from .db import audit

VERSION = "0.1.0"


def _fetch(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "yuritrade-rss/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def _parse(xml_text: str) -> list:
    """极简 RSS2.0/Atom 解析：title/link/pubDate。容错优先。"""
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    items = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
    for it in items:
        title = (it.findtext("title")
                 or it.findtext("{http://www.w3.org/2005/Atom}title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if not link:
            latom = it.find("{http://www.w3.org/2005/Atom}link")
            link = (latom.get("href") if latom is not None else "") or ""
        pub = (it.findtext("pubDate") or it.findtext("date")
               or it.findtext("{http://www.w3.org/2005/Atom}updated") or "")
        if title:
            out.append({"title": title[:200], "link": link[:400], "pub": pub[:40]})
    return out[:30]


def _feed_urls() -> list:
    out = []
    for part in os.environ.get("RSS_FEEDS", "").split(","):
        if "=" in part:
            name, url = part.split("=", 1)
            out.append((name.strip(), url.strip()))
    base = os.environ.get("RSSHUB_BASE_URL", "").rstrip("/")
    if base:
        for route in os.environ.get("RSSHUB_ROUTES", "").split(","):
            route = route.strip()
            if route:
                out.append((f"rsshub:{route.strip('/')}", f"{base}{route}"))
    return [(n, u) for n, u in out if u.startswith("http")]


def poll(conn: sqlite3.Connection) -> dict:
    """轮询全部配置源 → discovery_item（幂等+确定性分诊）。返回计数。"""
    fetched = saved = failed = 0
    from . import triage as _tri
    for name, url in _feed_urls():
        try:
            entries = _parse(_fetch(url))
            fetched += len(entries)
        except Exception as exc:
            failed += 1
            audit(conn, "rss_source_failed", actor="rss_poller",
                  detail={"source": name, "error": str(exc)[:120]})
            continue
        for e in entries:
            did = "rss-" + hashlib.sha1((e["link"] or e["title"]).encode()).hexdigest()[:12]
            if conn.execute("SELECT 1 FROM discovery_item WHERE discovery_id=?",
                            (did,)).fetchone():
                continue
            now = datetime.now(timezone.utc).isoformat()
            h = hashlib.sha256((e["title"] + e["link"]).encode()).hexdigest()
            conn.execute(
                "INSERT OR IGNORE INTO discovery_item(discovery_id, adapter_id,"
                " adapter_version, route_id, source_item_id, canonical_url, title,"
                " raw_payload_hash, source_published_at, first_seen_at, retrieved_at,"
                " fact_status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (did, "rss", VERSION, name[:40], e["link"][:80] or did, e["link"],
                 e["title"], h, e["pub"] or None, now, now, "unverified"))
            item = {"title": e["title"], "content": "", "source": {"tier": 1}}
            try:
                tri = _tri.fill(item)
                conn.execute("UPDATE discovery_item SET triage=? WHERE discovery_id=?",
                             (json.dumps(tri, ensure_ascii=False), did))
            except Exception:
                pass
            saved += 1
        conn.commit()
    if fetched or failed:
        audit(conn, "rss_poll", actor="rss_poller",
              detail={"fetched": fetched, "saved": saved, "failed": failed})
    return {"fetched": fetched, "saved": saved, "failed": failed}
