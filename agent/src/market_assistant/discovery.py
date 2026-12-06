"""消息发现层（规格 v5 §4.8 / §17 source_adapters.dailyhot）。

imsyy/DailyHotApi = 本期唯一热榜发现适配器（自部署，路由白名单）。
定位边界（v5 原话）：只做热榜发现和原文线索；不作官方事实源、不提供
方向分、不承诺低延迟、不增加 novelty/direction/独立事实来源数
（SRC-006）；找不到官方原文保持 unverified（SRC-001）。

环境变量：
    DAILYHOT_BASE_URL  自部署实例地址，如 http://127.0.0.1:6688
    DAILYHOT_ROUTES    逗号分隔白名单路由，默认 weibo,zhihu,36kr
    DAILYHOT_TIMEOUT   请求超时秒，默认 10
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import urllib.request
import uuid
from typing import Callable, Optional

ADAPTER_ID = "dailyhot"
ADAPTER_VERSION = "0.1.0"
DEFAULT_ROUTES = ("weibo", "zhihu", "36kr")


class DiscoveryError(RuntimeError):
    pass


def whitelisted_routes() -> tuple[str, ...]:
    raw = os.environ.get("DAILYHOT_ROUTES", "")
    return tuple(r.strip() for r in raw.split(",") if r.strip()) or DEFAULT_ROUTES


def _default_fetch(route: str) -> dict:
    base = os.environ.get("DAILYHOT_BASE_URL", "").rstrip("/")
    if not base:
        raise DiscoveryError("DAILYHOT_BASE_URL 未设置（需自部署 DailyHotApi）")
    url = f"{base}/{route}"
    req = urllib.request.Request(url, headers={"User-Agent": "market-assistant/0.1"})
    with urllib.request.urlopen(req, timeout=float(os.environ.get("DAILYHOT_TIMEOUT", "10"))) as r:
        return json.loads(r.read().decode("utf-8"))


def _items_of(payload: dict) -> list[dict]:
    """DailyHotApi 各路由返回结构有差异，宽松归一：找列表字段。"""
    if isinstance(payload, dict):
        for k in ("data", "items", "list", "result"):
            v = payload.get(k)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    return []


def _norm_item(route: str, idx: int, it: dict) -> dict:
    iid = str(it.get("id") or it.get("item_id") or it.get("uid")
              or hashlib.sha256(json.dumps(it, sort_keys=True,
                                           ensure_ascii=False).encode()).hexdigest()[:16])
    url = (it.get("url") or it.get("link") or it.get("address")
           or it.get("mobile_url") or it.get("href"))
    title = str(it.get("title") or it.get("name") or it.get("word") or "").strip()
    pub = (it.get("publish_time") or it.get("create_time") or it.get("timestamp")
           or it.get("date"))
    return {
        "source_item_id": f"{route}:{iid}",
        "canonical_url": str(url) if url else None,
        "title": title or f"[{route}]#{idx}",
        "source_published_at": str(pub) if pub else None,
        "raw": it,
    }


def fetch_discovery(conn: sqlite3.Connection,
                    fetcher: Optional[Callable[[str], dict]] = None,
                    routes: Optional[tuple[str, ...]] = None) -> dict:
    """拉白名单路由 → 归一 → 落 discovery_item（幂等，重复发现只更新首次时间）。

    返回 {"new": n, "seen": m, "errors": k}。热榜排名/重复出现不新增任何
    事实计数（SRC-006）——同 source_item_id 冲突即跳过。
    """
    from .db import utcnow
    fn = fetcher or _default_fetch
    allowed = routes if routes is not None else whitelisted_routes()
    new, seen, errs = 0, 0, 0
    now = utcnow()
    for route in allowed:
        try:
            payload = fn(route)
        except Exception:
            errs += 1
            continue                          # 单路由失败不拖垮整轮（SRC-008）
        for idx, it in enumerate(_items_of(payload)):
            n = _norm_item(route, idx, it)
            raw_hash = hashlib.sha256(
                json.dumps(n["raw"], sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()
            dup = conn.execute(
                "SELECT 1 FROM discovery_item WHERE adapter_id=? AND"
                " source_item_id=?", (ADAPTER_ID, n["source_item_id"])).fetchone()
            if dup:
                seen += 1
                continue                      # 重复出现：只算传播，不新增（SRC-006）
            conn.execute(
                "INSERT INTO discovery_item(discovery_id, adapter_id,"
                " adapter_version, route_id, source_item_id, canonical_url,"
                " title, raw_payload_hash, source_published_at, first_seen_at,"
                " retrieved_at, fact_status, coverage_flags)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), ADAPTER_ID, ADAPTER_VERSION, route,
                 n["source_item_id"], n["canonical_url"], n["title"], raw_hash,
                 n["source_published_at"], now, now, "unverified", "{}"))
            new += 1
    conn.commit()
    return {"new": new, "seen": seen, "errors": errs}
