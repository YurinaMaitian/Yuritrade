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



# 发现层屏蔽词（娱乐圈等非金融噪声）：环境变量 DISCOVERY_BLOCK_KEYWORDS
# 逗号分隔，默认覆盖常见娱乐类目；命中即丢弃（审计不计入，不进库）。
DEFAULT_BLOCK_KEYWORDS = (
    "明星,娱乐,综艺,演唱会,票房,出轨,离婚,婚礼,恋情,曝,瓜,粉丝,脱粉,"
    "路透,杀青,开机,定妆,红毯,颁奖,选秀,偶像,塌房,声明"
)


def block_keywords() -> tuple[str, ...]:
    raw = os.environ.get("DISCOVERY_BLOCK_KEYWORDS")
    if raw is not None:
        return tuple(k.strip() for k in raw.split(",") if k.strip())
    return _load_filters()["block_keywords"]


# 财经白名单：默认模式下，标题须命中至少一个财经关键词才入库
# （娱乐圈/社会百态/游戏/体育自然被过滤——比黑名单更彻底）。
# DISCOVERY_MODE=blocklist 可切回旧黑名单模式（全榜收，仅挡娱乐词）。
FINANCE_KEYWORDS = (
    "股,基金,ETF,etf,指数,沪指,深指,恒指,科创,创业板,北交所,港股,美股,A股,"
    "大盘,涨停,跌停,涨,跌,财报,年报,季报,营收,净利,利润,分红,回购,增持,"
    "减持,并购,重组,上市,IPO,ipo,退市,停牌,复牌,ST,板块,题材,龙头,主力,"
    "散户,融资,融券,杠杆,爆仓,央行,降准,加息,降息,MLF,LPR,GDP,CPI,PPI,"
    "PMI,国债,地方债,债,汇率,人民币,美元,黄金,白银,原油,油价,天然气,"
    "煤炭,钢铁,稀土,有色,铜,铝,锂,镍,芯片,半导体,AI,人工智能,算力,机器人,"
    "新能源,光伏,储能,电池,电动车,智能驾驶,医药,医疗,创新药,白酒,食品,"
    "地产,楼市,银行,券商,保险,信托,期货,外汇,北向,龙虎榜,大宗,订单,中标,"
    "产能,涨价,降价,缺货,库存,出口,进口,关税,制裁,管制,补贴,专项债,"
    "财爸,央妈,证监会,交易所,美联储,加息,非农数据,财报季,业绩,预告"
)


from pathlib import Path as _Path

_DEFAULT_FILTERS_PATH = _Path(__file__).resolve().parents[2] / "config" / "discovery_filters.json"
_FILTERS_PATH = os.environ.get("DISCOVERY_FILTERS_PATH", str(_DEFAULT_FILTERS_PATH))
_filters_cache: dict = {"mtime": 0.0, "data": None}


def _load_filters() -> dict:
    """v59：词表外置 config/discovery_filters.json（git 可审计、可回滚）。
    热路径零磁盘读——内存缓存 + 每次至多一次 stat() 探测 mtime，改文件秒级
    生效；文件缺失/损坏回退内置默认词表。"""
    default = {"finance_keywords": tuple(k for k in FINANCE_KEYWORDS.split(",") if k),
               "block_keywords": tuple(k for k in DEFAULT_BLOCK_KEYWORDS.split(",") if k.strip())}
    try:
        mtime = os.path.getmtime(_FILTERS_PATH)
    except OSError:
        return default
    if _filters_cache["data"] is not None and _filters_cache["mtime"] == mtime:
        return _filters_cache["data"]
    try:
        with open(_FILTERS_PATH, encoding="utf-8") as fh:
            raw = json.load(fh)
        data = {"finance_keywords": tuple(str(x).strip() for x in raw.get("finance_keywords", []) if str(x).strip()),
                "block_keywords": tuple(str(x).strip() for x in raw.get("block_keywords", []) if str(x).strip())}
    except (OSError, ValueError):
        data = default
    _filters_cache["mtime"] = mtime
    _filters_cache["data"] = data
    return data


def finance_keywords() -> tuple[str, ...]:
    raw = os.environ.get("DISCOVERY_FINANCE_KEYWORDS")
    if raw is not None:
        return tuple(k.strip() for k in raw.split(",") if k.strip())
    return _load_filters()["finance_keywords"]


def mode() -> str:
    return os.environ.get("DISCOVERY_MODE", "allowlist")


def is_relevant(title: str) -> bool:
    """allowlist（默认）：命中任一财经关键词 → 保留；否则丢弃。
    blocklist 模式：恒 True（由 is_blocked 负责过滤）。"""
    if mode() != "allowlist":
        return True
    t = (title or "").lower()
    return any(k.lower() in t for k in finance_keywords())


def is_blocked(title: str) -> bool:
    """命中屏蔽词 → 丢弃（返回 True）。金融内容不受影响。"""
    t = (title or "").lower()
    return any(k.lower() in t for k in block_keywords())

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
    new, seen, errs, blocked = 0, 0, 0, 0
    n_blocked = n_allow = 0
    now = utcnow()
    for route in allowed:
        try:
            payload = fn(route)
        except Exception:
            errs += 1
            continue                          # 单路由失败不拖垮整轮（SRC-008）
        for idx, it in enumerate(_items_of(payload)):
            n = _norm_item(route, idx, it)
            if is_blocked(n["title"]) or not is_relevant(n["title"]):
                blocked += 1                  # v47：黑名单+财经白名单双过滤
                if is_blocked(n["title"]):
                    n_blocked += 1
                else:
                    n_allow += 1
                continue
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
    # v74：过滤不再静默——每轮丢弃原因落 filter_stats（每日来源覆盖报告的原料；
    # 泛热榜条目量太大（百条/轮）不做逐条存档，计丢不存是防刷库的务实折中）
    try:
        from . import triage as _triage
        from .db import utcnow
        _triage.record_filter_stats(conn, ADAPTER_ID, ",".join(route_allowlist),
                                     new + seen + blocked, n_blocked, n_allow, new,
                                     utcnow())
        conn.commit()
    except Exception:
        pass
    return {"new": new, "seen": seen, "errors": errs, "blocked": blocked}
