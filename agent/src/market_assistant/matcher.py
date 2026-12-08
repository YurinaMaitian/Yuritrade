"""统一实体匹配器（v118）：code6+名称子串匹配，三消费方共用。

数据源：instrument（code6/name）。entity_alias 表就位后在 symbol_terms 内扩展
别名来源，消费方零改动——一处修，处处灵。带 TTL 缓存（instrument 日更级）。"""
import sqlite3
import time

_TTL = 300.0
_cache: dict = {}


def symbol_terms(conn: sqlite3.Connection, symbol: str) -> list:
    """单标的匹配词表（长词优先）：instrument.name + code6；无 instrument 行时
    退化为代码本身。entity_alias 接入点（v118 预留）。"""
    now = time.time()
    hit = _cache.get(symbol)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    terms: list = []
    try:
        row = conn.execute("SELECT code6, name FROM instrument WHERE symbol=?",
                           (symbol,)).fetchone()
    except sqlite3.Error:
        row = None
    if row:
        # 优先级：名称 > 代码（名称语义更强；len 排序无意义——词表是同标的的，
        # 先后只影响 match 返回的第一个命中词）
        for v in (row[1], row[0]):
            if v and str(v).strip():
                terms.append(str(v).strip())
    if not terms:
        code6 = (symbol or "").split(".")[0]
        if code6:
            terms.append(code6)
    terms = list(dict.fromkeys(terms))
    _cache[symbol] = (now, terms)
    return terms


def match(text: str, terms: list, max_hits: int = 1) -> list:
    """text 命中 terms 即返回 truthy 列表（元素=命中词，长词优先序）。
    纯子串、确定性、零 LLM。"""
    if not text:
        return []
    out = []
    for t in terms or []:
        if t and t in text:
            out.append(t)
            if len(out) >= max_hits:
                break
    return out


def refresh_cache() -> None:
    _cache.clear()
