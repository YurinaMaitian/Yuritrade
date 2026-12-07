"""cninfo（巨潮资讯）历史公告适配器。

- fetcher 可注入：测试用 fixture JSON；真实路径用受控 requests（限速、
  遵守站点访问规则，不绕过反爬）；
- 时间规则（保守）：盘中公告当日可见；15:00 后或非交易日公告
  visible_at = 下一开市日 09:00（TIME-004）；
- 日历通过注入的 is_open/next_session 查询，无记录 fail-closed。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Callable, Optional

from ..sources.collector import RawDocument

CNINFO_QUERY_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
STATIC_BASE = "http://static.cninfo.com.cn/"
CN_TZ = timezone(timedelta(hours=8))

Fetcher = Callable[[str, dict], bytes]   # (url, form) -> response body


def real_fetcher(min_interval_seconds: float = 1.0) -> Fetcher:
    """真实抓取：限速 + 常规请求头；403/429/验证码时抛错降频，不绕过。"""
    import requests
    last = {"t": 0.0}

    def fetch(url: str, form: Optional[dict]) -> bytes:
        wait = min_interval_seconds - (time.monotonic() - last["t"])
        if wait > 0:
            time.sleep(wait)
        last["t"] = time.monotonic()
        headers = {"User-Agent": "Mozilla/5.0 (research; contact: local)",
                   "Referer": "http://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search"}
        if form is None:
            resp = requests.get(url, timeout=30, headers=headers)   # 元数据 GET
        else:
            resp = requests.post(url, data=form, timeout=30, headers=headers)
        if resp.status_code in (403, 429):
            raise RuntimeError(f"cninfo 拒绝访问（HTTP {resp.status_code}）：降频或停用，不绕过")
        resp.raise_for_status()
        return resp.content
    return fetch


@dataclass
class CninfoAnnouncement:
    announcement_id: str
    symbol: str
    title: str
    published_at: str          # ISO（东八区）
    adjunct_url: str           # 相对路径
    page_column: str = "sse"   # szse / sse

    @property
    def full_url(self) -> str:
        return STATIC_BASE + self.adjunct_url


ORG_LIST_URL = "http://www.cninfo.com.cn/new/data/szse_stock.json"
_ORG_CACHE: dict[str, str] = {}
_ORG_MISSING: set[str] = set()   # v54 负缓存：ETF 等非股票标的不在 cninfo 证券列表，
                                  # 不缓存会让每个 tick 都重拉列表再抛异常（浪费+刷日志）


def resolve_org_id(symbol6: str, fetcher: Fetcher) -> str:
    """查 cninfo 证券元数据拿 orgId（stock 参数必须 "代码,orgId"，只给代码返回空）。"""
    if symbol6 in _ORG_CACHE:
        return _ORG_CACHE[symbol6]
    if symbol6 in _ORG_MISSING:
        raise RuntimeError(f"cninfo 证券列表中找不到 {symbol6}")
    body = json.loads(fetcher(ORG_LIST_URL, None).decode("utf-8", errors="ignore"))
    for item in body.get("stockList", []):
        if item.get("code") == symbol6:
            _ORG_CACHE[symbol6] = item["orgId"]
            return item["orgId"]
    _ORG_MISSING.add(symbol6)
    raise RuntimeError(f"cninfo 证券列表中找不到 {symbol6}")


def fetch_announcements(symbol: str, start_date: str, end_date: str,
                        fetcher: Optional[Fetcher] = None,
                        page_size: int = 30,
                        column: str = "szse") -> list[CninfoAnnouncement]:
    """拉取 [start_date, end_date] 区间的公告列表（自动翻页）。

    fixture 测试注入 fetcher 即可，无需网络。
    """
    fetcher = fetcher or real_fetcher()
    stock_param = f"{symbol},{resolve_org_id(symbol, fetcher)}"
    out: list[CninfoAnnouncement] = []
    page = 1
    while True:
        form = {
            "pageNum": page, "pageSize": page_size, "column": column,
            "tabName": "fulltext", "plate": "", "stock": stock_param,
            "searchkey": "", "secid": "", "category": "", "trade": "",
            "seDate": f"{start_date}~{end_date}",
            "sortName": "", "sortType": "", "isHLtitle": "true",
        }
        body = json.loads(fetcher(CNINFO_QUERY_URL, form).decode("utf-8", errors="ignore"))
        anns = body.get("announcements") or []
        for a in anns:
            ts_ms = a.get("announcementTime")
            if not ts_ms:
                continue
            published = datetime.fromtimestamp(ts_ms / 1000, tz=CN_TZ).isoformat(timespec="seconds")
            out.append(CninfoAnnouncement(
                announcement_id=str(a.get("announcementId") or a.get("adjunctUrl")),
                symbol=symbol,
                title=(a.get("announcementTitle") or "").strip(),
                published_at=published,
                adjunct_url=a.get("adjunctUrl") or "",
                page_column=column,
            ))
        if not anns or len(anns) < page_size:
            break
        page += 1
    return out


def visible_time(published_at: str,
                 is_open: Callable[[str], bool],
                 next_session: Callable[[str], Optional[str]],
                 close_hhmm: str = "15:00") -> str:
    """保守可见时间（TIME-004）：盘中当日可见；盘后/非交易日 → 下一开市日 09:00。

    日历无记录（is_open=False 且无 next_session）→ fail-closed 抛错。
    """
    date_part = published_at[:10]
    time_part = published_at[11:16] if len(published_at) > 10 else "00:00"
    if is_open(date_part) and time_part < close_hhmm:
        return published_at
    nxt = next_session(date_part)
    if not nxt:
        raise RuntimeError(f"日历无 {date_part} 之后的开市记录：fail-closed")
    return f"{nxt}T09:00:00+08:00"


def to_raw_document(ann: CninfoAnnouncement, content: bytes) -> RawDocument:
    """公告 → RawDocument。可见时间在 ingest 后由调用方按 visible_time() 结果更新。"""
    return RawDocument(
        source_id=f"cninfo_{ann.page_column}",
        source_url=ann.full_url,
        title=ann.title,
        published_at=ann.published_at[:10],          # 去重键用日期粒度
        content=content,
        content_type="application/pdf",
    )


def fetch_document(ann: CninfoAnnouncement, fetcher: Optional[Fetcher] = None) -> bytes:
    """抓取公告 PDF 原文（GET；限速同列表）。"""
    fetcher = fetcher or real_fetcher()
    return fetcher(ann.full_url, None)
