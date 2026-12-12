"""L2 快媒体源（规格 v5 §4.1 L2 分层 / §5.6.2 第 3 级公开访问）。

三源轮询，盘中自动刷新——解决"自己去 App 刷快讯来不及"的问题：
- 同花顺快讯  http://news.10jqka.com.cn/today_list/index_{page}.shtml
- 财联社电报  api/cache 签名接口（v163 复活；算法对照 RSSHub lib/routes/cls）

合规纪律与发现层同一套：结果入 discovery_item（adapter_id='l2_flash'），
# v49：快讯源是财经垂直媒体，标题极简（如"000921，被责令改正"），
# 只过发现层黑名单、不受 dailyhot 泛热榜的财经白名单约束；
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
import time
import urllib.request
import uuid
from typing import Callable, Optional

ADAPTER = "l2_flash"
VERSION = "0.1.5"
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


def _cls_sign(params: dict) -> str:
    """财联社 api/cache 签名：排序参数串 → SHA1 → MD5。
    算法对照 RSSHub lib/routes/cls/utils.ts（社区维护；改版换 sv 即失效按 RSSHub 更新）。
    2026-12-10 服务器实测 errno=0 / roll_data 20 条。"""
    qs = urllib.parse.urlencode(sorted(params.items()))
    return hashlib.md5(hashlib.sha1(qs.encode()).hexdigest().encode()).hexdigest()


def _get_cls(url: str) -> str:
    # cls 有 WAF：必须带 Referer（裸 curl 只拿到 ~17KB SSR 空壳）
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA["User-Agent"],
        "Referer": "https://www.cls.cn/telegraph",
    })
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read().decode("utf-8")


CLS_API = "https://www.cls.cn/api/cache"
CLS_PARAMS = {"name": "telegraph", "app": "CailianpressWeb",
              "os": "web", "sv": "8.7.9"}


def fetch_cls_telegraph(fetch: Optional[Callable[[str], str]] = None,
                        **_kw) -> list[dict]:
    """财联社电报（v163 签名接口复活）→ [{id,title,url,ts,source}]。
    v57 旧 nodeapi 已下线；errno!=0 视为源故障上抛（计 stats error，SRC-008）。
    subjects=板块tag / stock_list=指名标的 经 coverage_flags 落库（v165 兑现）。"""
    do = fetch or _get_cls
    params = dict(CLS_PARAMS)
    params["sign"] = _cls_sign(params)
    url = f"{CLS_API}?{urllib.parse.urlencode(params)}"
    payload = json.loads(do(url))
    if payload.get("errno") not in (0, None):
        raise RuntimeError(f"cls api errno={payload.get('errno')}")
    out = []
    for it in (payload.get("data") or {}).get("roll_data") or []:
        title = re.sub(r"<[^>]+>", "", str(it.get("title") or it.get("content") or ""))[:150]
        if not title:
            continue
        cid = str(it.get("id") or hashlib.sha1(title.encode()).hexdigest()[:16])
        out.append({"id": cid,
                    "title": title,
                    "url": f"https://www.cls.cn/detail/{cid}",
                    "ts": str(it.get("ctime") or ""),
                    "source": "财联社电报",
                    "subjects": it.get("subjects"),
                    "stock_list": it.get("stock_list"),
                    "level": it.get("level")})
    return out[:40]


EM_URL = ("https://np-weblist.eastmoney.com/comm/web/getFastNewsList"
          "?client=web&biz=web_724&fastColumn={col}&sortEnd=&pageSize=50"
          "&req_trace={ts}")
# v59 多栏目（2026-12-07 实测）：101=A股大盘播报 102=港股 103=A股个股电报
# 104=综合/要闻。四栏目 ≈ 同花顺快讯页 tab 结构；可用 EM_FAST_COLUMNS 覆盖。
EM_FAST_COLUMNS = os.environ.get(
    "EM_FAST_COLUMNS",
    # v65 全量栏目（2026-12-07 实测）：100/105/106/110 承载政治局级政策要闻，
    # 107 宏观汇率 108 债券 109 ETF——补全政策覆盖盲区；同题跨栏目按标题去重
    "100,101,102,103,104,105,106,107,108,109,110")


def fetch_em_flash(fetch: Optional[Callable[[str], str]] = None,
                   **_kw) -> list[dict]:
    """东财快讯（7×24，免费无 key，2026-12-07 服务器实测）。

    v59：多栏目轮询 + 跨栏目同题去重（同一事件在不同栏目 code 不同、
    标题相同，按标题去重只入一次）。响应 data.fastNewsList[]（大写 N）：
    标题在 summary（可能含 <em> 标签），showTime 毫秒 epoch，code 稳定
    id，url 可空。失败抛异常计入 stats error。
    """
    fetch = fetch or _get
    out: list[dict] = []
    seen_titles: set[str] = set()
    for col in [c.strip() for c in EM_FAST_COLUMNS.split(",") if c.strip()]:
        payload = json.loads(fetch(EM_URL.format(ts=int(time.time() * 1000),
                                                 col=col)))
        for it in (payload.get("data") or {}).get("fastNewsList") or []:
            raw = str(it.get("title") or it.get("summary") or "")
            title = re.sub(r"<[^>]+>", "", raw).strip()[:150]
            if not title or title in seen_titles:
                continue   # 跨栏目同题去重
            seen_titles.add(title)
            out.append({
                "id": str(it.get("code") or hashlib.sha1(title.encode()).hexdigest()[:16]),
                "title": title,
                "url": it.get("url") or "",
                "ts": str(it.get("showTime") or ""),
                "source": "东财快讯",
            })
    return out[:60]


FETCHERS = {"ths": fetch_ths_flash, "cls": fetch_cls_telegraph, "em": fetch_em_flash}


def poll_flash(conn: sqlite3.Connection,
               fetch: Optional[Callable[[str], str]] = None,
               sources: Optional[tuple[str, ...]] = None,
               **kwargs) -> dict:
    """轮询启用的快媒体源 → 归一入 discovery_item（幂等，L2 分级标记）。

    返回 {source: {"new": n, "seen": m, "error": k}}。
    """
    from .db import utcnow
    enabled = sources or tuple(
        s.strip() for s in os.environ.get("FLASH_SOURCES", "ths,em,cls").split(",")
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
        from . import triage as _triage
        _triage.ensure_columns(conn)
        for it in items:
            if not it.get("title"):
                continue
            # v74 原始先归档（规划拍板）：被拦条目仍入库、filter_flags 标 blocked，
            # 过滤只控制展示/深加工（面板与简报查询侧排除）——不再静默丢弃
            blocked_flag = 0
            if is_blocked(it["title"]):
                s["blocked"] = s.get("blocked", 0) + 1
                blocked_flag = 1
            sid = f"{name}:{it['id']}"
            raw = json.dumps(it, sort_keys=True, ensure_ascii=False)
            h = hashlib.sha256(raw.encode()).hexdigest()
            dup = conn.execute(
                "SELECT 1 FROM discovery_item WHERE adapter_id=? AND"
                " source_item_id=?", (ADAPTER, sid)).fetchone()
            if dup:
                s["seen"] += 1
                continue
            tri = _triage.fill(conn, {"title": it["title"], "adapter_id": ADAPTER,
                                     "fact_status": "unverified"})
            conn.execute(
                "INSERT INTO discovery_item(discovery_id, adapter_id,"
                " adapter_version, route_id, source_item_id, canonical_url,"
                " title, raw_payload_hash, source_published_at, first_seen_at,"
                " retrieved_at, fact_status, coverage_flags, filter_flags, triage)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), ADAPTER, VERSION, name, sid,
                 it.get("url"), it["title"][:200], h,
                 it.get("ts"), now, now, "unverified",
                 json.dumps({"tier": "L2", "source_name": it.get("source"),
                            # v165：板块tag/指名标的/等级随条落库（FLASH_ALERT 实体命中白送）
                            **({"subjects": it["subjects"]} if it.get("subjects") else {}),
                            **({"stock_list": it["stock_list"]} if it.get("stock_list") else {}),
                            **({"level": it["level"]} if it.get("level") else {})},
                            ensure_ascii=False),
                 json.dumps({"blocked": blocked_flag}, ensure_ascii=False, separators=(",", ":")),  # compact：与查询侧 LIKE 匹配
                 json.dumps(tri, ensure_ascii=False)))
            if not blocked_flag:
                s["new"] += 1
            else:
                s.setdefault("archived_blocked", 0)
                s["archived_blocked"] += 1
        conn.commit()
        stats[name] = s
    return stats
