"""夜间筛选器（v116，2026-12-08）：全 A 日线候选生成——"agent 自选关注股"的水泵。

两段式（§4.5）：确定性初筛全市场 → top N 写核心表 candidate_list（v116：深研 prompt 富化+空deep可重研）
（v5 原 schema：list_date/symbol/source/rank/note——note 存 JSON 含初筛原因与深研）；
LLM 深研（deep_research）更新同行 note。候选≠订单：forward --include-candidates
启动时把当日 nightly_screen 源候选并入行情池（重启换血）。
每只候选记可解释原因；v85/v86 曾自建平行 schema（生产必崩）——本版对齐核心表。
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone, timedelta
from statistics import median

from .db import audit

SRC = "nightly_screen"
# v130 候选三委员会源：量化 / 情报提名 / 议题股（消费端必须按整组查询）
INTEL_SRC = "intel_signal"
ISSUE_SRC = "issue_watch"
SOURCES = (SRC, INTEL_SRC, ISSUE_SRC)
SRC_IN = "('nightly_screen','intel_signal','issue_watch')"
TOP_N = int(os.environ.get("MA_SCREEN_TOP", "50"))
MIN_DAYS = 60
MIN_TURNOVER = 5e7
PRICE_BAND = (2.0, 300.0)

DEEP_SCHEMA = {
    "type": "object",
    "properties": {
        "support": {"type": "array", "items": {"type": "string"}},
        "against": {"type": "array", "items": {"type": "string"}},
        "unknowns": {"type": "array", "items": {"type": "string"}},
        "tomorrow_triggers": {"type": "array", "items": {"type": "string"}},
        "invalidations": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["support", "against", "tomorrow_triggers"],
}


def _daily(conn, symbol, limit=80):
    return conn.execute(
        "SELECT substr(bar_end_ts,1,10) d, close, volume FROM minute_bar"
        " WHERE symbol=? AND source='akshare_daily'"
        " GROUP BY d ORDER BY d DESC LIMIT ?", (symbol, limit)).fetchall()


def _upsert(conn, day, symbol, name, rank, reasons: dict):
    note = json.dumps({"name": name, **reasons}, ensure_ascii=False)
    conn.execute(
        "INSERT INTO candidate_list(list_date, symbol, source, rank, note)"
        " VALUES(?,?,?,?,?)"
        " ON CONFLICT(list_date, symbol, source) DO UPDATE SET"
        " rank=excluded.rank, note=excluded.note",
        (day, symbol, SRC, rank, note))


def latest_day(conn) -> str | None:
    r = conn.execute(
        "SELECT MAX(list_date) FROM candidate_list WHERE source IN " + SRC_IN).fetchone()
    return r[0] if r else None


def screen(conn: sqlite3.Connection, day: str = None, top: int = TOP_N) -> dict:
    if day is None:
        day = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    stats = {"universe": 0, "hist_short": 0, "illiquid": 0, "price_out": 0, "picked": 0}
    rows = conn.execute(
        "SELECT symbol, name, is_st, is_etf FROM instrument"
        " WHERE list_status='L' AND is_st=0 AND is_etf=0").fetchall()
    scored = []
    for r in rows:
        stats["universe"] += 1
        hist = _daily(conn, r["symbol"])
        if len(hist) < MIN_DAYS:
            stats["hist_short"] += 1
            continue
        closes = [float(h["close"]) for h in hist]
        vols = [float(h["volume"]) for h in hist[:20]]
        price = closes[0]
        if not (PRICE_BAND[0] <= price <= PRICE_BAND[1]):
            stats["price_out"] += 1
            continue
        medvol = median(vols)
        turnover = medvol * price
        if turnover < MIN_TURNOVER:
            stats["illiquid"] += 1
            continue
        ma20 = sum(closes[:20]) / 20
        ma5 = sum(closes[:5]) / 5
        trend = "向上" if ma5 > ma20 else ("向下" if ma5 < ma20 * 0.98 else "走平")
        scored.append({"symbol": r["symbol"], "name": r["name"] or "", "score": turnover,
                       "reasons": {"20日均额_亿": round(turnover / 1e8, 2),
                                   "均线": f"MA5{'>' if ma5 > ma20 else '<'}MA20（{trend}）",
                                   "收盘": price, "历史天数": len(hist)}})
    scored.sort(key=lambda x: -x["score"])
    for i, it in enumerate(scored[:top]):
        _upsert(conn, day, it["symbol"], it["name"], i + 1, it["reasons"])
    conn.commit()
    stats["picked"] = len(scored[:top])
    audit(conn, "nightly_screen", actor="nightly_screen",
          detail={"day": day, **stats})
    return {"day": day, **stats}


def _tech_summary(conn: sqlite3.Connection, symbol: str) -> str:
    """近20交易日技术摘要（v129，确定性计算——技术面组装不靠 LLM 编数字）：
    区间涨跌/最新收盘/MA20偏离/量比/日均振幅/5日高低/5日动量，单行文本进深研 prompt。"""
    try:
        rows = conn.execute(
            "SELECT bar_end_ts, high, low, close, volume FROM minute_bar"
            " WHERE symbol=? AND is_final=1 ORDER BY bar_end_ts DESC LIMIT 6000",
            (symbol,)).fetchall()
    except sqlite3.Error:
        return ""
    days: dict = {}
    for r in rows:  # DESC：当天首行=最后一根 bar（close 正确），高低量需累计
        d = (r["bar_end_ts"] or "")[:10]
        try:
            h, l, c, v = float(r["high"]), float(r["low"]), float(r["close"]), int(r["volume"])
        except (TypeError, ValueError):
            continue
        if d not in days:
            days[d] = {"close": c, "high": h, "low": l, "vol": v}
        else:
            days[d]["high"] = max(days[d]["high"], h)
            days[d]["low"] = min(days[d]["low"], l)
            days[d]["vol"] += v
    seq = sorted(days.items())
    closes = [v["close"] for _, v in seq]
    vols = [v["vol"] for _, v in seq]
    n = len(closes)
    if n < 5:
        return f"近{n}日数据不足（技术面摘要需≥5日）"
    last = closes[-1]
    w = min(20, n)
    ma20 = sum(closes[-w:]) / w
    vol_ma = sum(vols[-w:]) / w
    base = closes[-min(21, n)]
    chg = (last / base - 1) * 100 if base else 0.0
    dev = (last / ma20 - 1) * 100 if ma20 else 0.0
    rvol = vols[-1] / vol_ma if vol_ma else 0.0
    atr = (sum(v["high"] - v["low"] for _, v in seq[-min(14, n):])
           / min(14, n) / last * 100) if last else 0.0
    h5 = max(v["high"] for _, v in seq[-5:])
    l5 = min(v["low"] for _, v in seq[-5:])
    m5 = (last / closes[-6] - 1) * 100 if n >= 6 and closes[-6] else 0.0
    return (f"近{w}日：区间{chg:+.1f}%｜收盘{last:.2f}｜MA20偏离{dev:+.1f}%｜"
            f"量比{rvol:.2f}｜日均振幅{atr:.1f}%｜5日高{h5:.2f}/低{l5:.2f}｜5日动量{m5:+.1f}%")


def _norm_item(x) -> str:
    """v128：模型（如 deepseek）会把列表项输出成对象（如触发条件给
    {condition, meaning}）——入库前统一压成字符串，防前端 React #31。"""
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        for k in ("condition", "meaning", "title", "trigger", "text", "point"):
            if x.get(k):
                return str(x[k])
        return json.dumps(x, ensure_ascii=False)
    return str(x)


def _intel_digest(conn: sqlite3.Connection, symbol: str, name: str,
                  days: int = 7, limit: int = 8) -> list:
    """确定性情报摘要（v116 建；v118 换 matcher 心脏）：近 N 日命中该标的的
    解读卡（附源快讯标题）。只依赖已归档 event_card/discovery_item——可审计、
    可冻结回放；不联网、不调用 LLM。词表=instrument.name+code6（别名扩展在
    matcher.symbol_terms 内，消费方零改动）。无命中返回 []。"""
    from . import matcher as _mt
    since = (datetime.now(timezone(timedelta(hours=8)))
             - timedelta(days=days)).strftime("%Y-%m-%d")
    terms = _mt.symbol_terms(conn, symbol)
    if name and name not in terms:
        terms = sorted(set(terms + [name]), key=len, reverse=True)
    if not terms:
        return []
    try:
        rows = conn.execute(
            "SELECT e.created_at, e.importance, e.theme, e.what, d.title"
            " FROM event_card e JOIN discovery_item d ON d.discovery_id = e.discovery_id"
            " WHERE e.created_at >= ? ORDER BY e.created_at DESC LIMIT ?",
            (since, 200)).fetchall()
    except sqlite3.Error:
        return []   # v125-fix：老库/裸夹具无解读卡表——空情报降级，不炸深研
    out = []
    for r in rows:
        text = f"{r['theme'] or ''} {r['title'] or ''} {r['what'] or ''}"
        if not _mt.match(text, terms):
            continue
        out.append({
            "ts": (r["created_at"] or "")[:16],
            "importance": r["importance"] or "",
            "theme": r["theme"] or "",
            "title": r["title"] or "",
            "what": (r["what"] or "")[:80],
        })
        if len(out) >= limit:
            break
    return out


def deep_research(conn: sqlite3.Connection, analyzer, day: str = None,
                  limit: int = 20) -> dict:
    if day is None:
        day = latest_day(conn)
    if not day:
        return {"error": "no_list"}
    items = conn.execute(
        "SELECT symbol, rank, note FROM candidate_list"
        " WHERE list_date=? AND source IN " + SRC_IN + " ORDER BY rank LIMIT ?",
        (day, limit)).fetchall()
    done = failed = skipped = 0
    intel_hits = 0
    for it in items:
        try:
            reasons = json.loads(it["note"] or "{}")
        except ValueError:
            reasons = {}
        # v116：空 deep（{}）视为未完成，允许重研；只有非空 deep 才跳过
        if reasons.get("deep"):
            skipped += 1
            continue
        name = reasons.get("name", "")
        intel = _intel_digest(conn, it["symbol"], name)
        intel_hits += len(intel)
        intel_txt = "\n".join(
            f"- [{x['ts']}] [{x['importance']}] {x['title']}：{x['what']}" for x in intel
        ) or "（近7日库内无该标的相关快讯/解读卡）"
        base_reasons = {k: v for k, v in reasons.items() if k != "deep"}
        # v121：关联议题注入（开放议题按 symbol/情报文本匹配）+ 消费记录落库
        # v125-fix：老库/裸夹具无议题与 digest 表——幂等建表，fail-soft 不炸深研
        from . import issue_tracker as _it, premarket as _pm
        _it.ensure_tables(conn)
        _pm.ensure_tables(conn)
        rel = _it.related_issues(conn, symbol=it["symbol"],
                                 via_text=intel_txt)
        # v122：盘前 digest 消费（8:30 整合、9:00 深研的共享原料）
        from . import premarket as _pm
        digest_lines = []
        for t in _pm.digest_for(conn, it["symbol"], day):
            watch = "；".join((t.get("watch") or [])[:3])
            digest_lines.append(
                f"- 【{t.get('theme','')}】{t.get('summary','')}"
                f"{('｜盯：' + watch) if watch else ''}")
        digest_txt = ("盘前主题整合（截止今日 8:30）：\n" + "\n".join(digest_lines) + "\n"
                      if digest_lines else "")
        issue_txt = ""
        if rel:
            lines = []
            for ri in rel:
                summ = _it.latest_summary(conn, ri["issue_id"])
                states = _it._node_states(conn, ri["issue_id"])
                v_no = summ["version"] if summ else None
                body = (summ["content"][:150] if summ else "（尚无摘要）")
                lines.append(f"- 《{ri['title']}》（节点：{states}）"
                             f"摘要 v{v_no}：{body}")
                _it.record_ref(conn, ri["issue_id"], v_no, "candidate_deep",
                               f"{it['symbol']}:{day}", states)
            issue_txt = ("相关议题（跨日跟踪，注意节点与失效条件）：\n"
                         + "\n".join(lines) + "\n")
        try:
            prompt = (
                f"你是卖方研究助理。标的：{name or it['symbol']}"
                f"（{it['symbol']}），当日流动性初筛入选（rank {it['rank']}）。\n"
                f"初筛入选原因：{json.dumps(base_reasons, ensure_ascii=False)}\n"
                f"近20日技术摘要（确定性计算，非模型推测）：{_tech_summary(conn, it['symbol'])}\n"
                f"近7日相关资讯（系统已归档快讯/解读卡）：\n{intel_txt}\n"
                + digest_txt + issue_txt +
                "任务：结合上述材料与公开知识输出 JSON：support(≤3)/against(≤3)/"
                "unknowns/tomorrow_triggers(≤3)/invalidations(≤2)。要求："
                "论据必须具体（含主体/数字/事件名），禁止‘业绩稳健/值得关注’式"
                "空泛套话；材料不足或无法核实的进 unknowns；禁止编造实时行情数据。"
                "可证伪纪律（FAL-002）：条件句中的条件必须是可机器检查的具体"
                "条件（明确价位/日期/事件名），禁止‘如果回暖/如果走强’式双向"
                "不可证伪表述；所有价位判断必须标注来源（技术摘要/资讯/模型推测）；"
                "tomorrow_triggers 每条必须含明确触发价或可核对事件，禁止‘关注"
                "量能配合’式无主语表述。")
            result = analyzer.analyze("candidate_deep", prompt, DEEP_SCHEMA)
        except Exception as exc:
            audit(conn, "candidate_deep_failed", actor="nightly_screen",
                  detail={"symbol": it["symbol"], "error": str(exc)[:160]})
            failed += 1
            continue
        if not getattr(result, "ok", False):
            failed += 1
            audit(conn, "candidate_deep_not_ok", actor="nightly_screen",
                  detail={"symbol": it["symbol"]})
            continue
        deep = result.structured or {}
        for _k in ("support", "against", "unknowns", "tomorrow_triggers", "invalidations"):
            if isinstance(deep.get(_k), list):
                deep[_k] = [_norm_item(x) for x in deep[_k]]
        deep["intel_n"] = len(intel)   # 审计：本次深研参考了几条库内资讯
        reasons["deep"] = deep
        conn.execute(
            "UPDATE candidate_list SET note=? WHERE list_date=? AND symbol=? AND source=?",
            (json.dumps(reasons, ensure_ascii=False), day, it["symbol"], SRC))
        conn.commit()
        done += 1
    summary = {"day": day, "deep_done": done, "failed": failed,
               "skipped": skipped, "intel": intel_hits}
    audit(conn, "candidate_deep_research", actor="nightly_screen", detail=summary)
    # v212：板块集中度体检（D7 纪律；单因子暴露的确定性告警账）
    sector_concentration(conn, day)
    return summary


def sector_concentration(conn: sqlite3.Connection, day: str = None,
                         threshold: float = None) -> dict:
    """候选池板块集中度：top 板块占比 >= 阈值 → 审计 sector_concentration_warning。

    §165 评审采纳项（AI capex 链 14 只中 11 只的单因子暴露实案）。
    阈值 env MA_SECTOR_WARN_THRESHOLD（默认 0.4）。纯读取，不改业务数据。
    """
    import os as _os
    if threshold is None:
        try:
            threshold = float(_os.environ.get("MA_SECTOR_WARN_THRESHOLD", "0.4"))
        except ValueError:
            threshold = 0.4
    if day is None:
        day = latest_day(conn)
    if not day:
        return {"warning": False}
    try:
        rows = conn.execute(
            "SELECT COALESCE(i.sector, '(未分类)') sector, COUNT(*) n"
            " FROM candidate_list c LEFT JOIN instrument i"
            " ON i.symbol = c.symbol"
            " WHERE c.list_date=? AND c.source IN"
            " ('nightly_screen','intel_signal','issue_watch')"
            " GROUP BY COALESCE(i.sector, '(未分类)')"
            " ORDER BY n DESC", (day,)).fetchall()
    except sqlite3.Error:
        return {"warning": False}   # 老库无 sector 列：安静降级
    total = sum(int(r[1]) for r in rows) or 1
    top_sector, top_n = (rows[0][0], int(rows[0][1])) if rows else ("", 0)
    share = top_n / total
    result = {"day": day, "total": total, "top_sector": top_sector,
              "top_n": top_n, "share": round(share, 3), "threshold": threshold,
              "warning": bool(rows) and share >= threshold}
    if result["warning"]:
        audit(conn, "sector_concentration_warning", actor="nightly_screen",
              detail=result)
        conn.commit()
    return result



def _norm_symbol(raw: str):
    """'600176'→'600176.SH'（6→SH，0/3→SZ）；标准形直过；无法识别返回 None。"""
    s = (raw or "").strip()
    if not s:
        return None
    if "." in s:
        return s
    if len(s) == 6 and s.isdigit():
        if s[0] == "6":
            return s + ".SH"
        if s[0] in "03":
            return s + ".SZ"
    return None


def _intel_picks(conn: sqlite3.Connection, day: str, limit: int = 5) -> list:
    """情报提名（v130）：当日解读卡确定性匹配(matcher)全市场 instrument；
    方向过滤——why/what 正负关键词净分>0 才计数（利空热度不当利好）；按提及数降序。"""
    try:
        cards = conn.execute(
            "SELECT e.theme, e.what, e.why, e.affected_symbols_json, d.title FROM event_card e"
            " JOIN discovery_item d ON d.discovery_id = e.discovery_id"
            " WHERE e.created_at LIKE ?", (day + "%",)).fetchall()
        inst = conn.execute("SELECT symbol, code6, name FROM instrument").fetchall()
    except sqlite3.Error:
        return []
    POS = ("受益", "利好", "支撑", "上调", "涨价", "中标", "扩产")
    NEG = ("承压", "利空", "处罚", "立案", "下调", "砍单", "退市")
    scores: dict = {}
    for card in cards:
        text = f"{card['theme'] or ''} {card['title'] or ''} {card['what'] or ''}"
        dtext = f"{card['why'] or ''} {card['what'] or ''}"
        pos = sum(1 for k in POS if k in dtext)
        neg = sum(1 for k in NEG if k in dtext)
        if neg > pos:
            continue
        # v137：affected_symbols 带方向（新：{symbol,direction}；旧：裸字符串=中性）
        llm_pos: set = set()
        llm_neg: set = set()
        try:
            raw_tags = json.loads(card["affected_symbols_json"] or "[]")
            for x in raw_tags:
                if isinstance(x, dict):
                    sym = str(x.get("symbol", "")).strip()
                    if x.get("direction") == "承压":
                        llm_neg.add(sym)
                    else:
                        llm_pos.add(sym)
                else:
                    llm_pos.add(str(x).strip())
        except (ValueError, TypeError):
            llm_pos, llm_neg = set(), set()
        for it in inst:
            nm = (it["name"] or "").strip()
            c6 = (it["code6"] or "").strip()
            if it["symbol"] in llm_neg or c6 in llm_neg:
                continue
            if ((nm and nm in text) or (c6 and c6 in text)
                    or it["symbol"] in llm_pos or c6 in llm_pos):
                s = scores.setdefault(it["symbol"], {"n": 0, "last": ""})
                s["n"] += 1
                if not s["last"]:
                    s["last"] = (card["title"] or card["theme"] or "")[:80]
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1]["n"], kv[0]))[:limit]
    return [(sym, {"intel_hits": v["n"], "intel_last": v["last"]})
            for sym, v in ranked]




def _recent_spike(conn: sqlite3.Connection, symbol: str,
                  days: int = 5, limit_pct: float = 30.0) -> bool:
    """v131 防爆涨：近 N 日涨幅超 limit% 的票不进量化槽（高位放量多半是派发）。"""
    try:
        rows = conn.execute(
            "SELECT DISTINCT substr(bar_end_ts,1,10) d, close FROM minute_bar"
            " WHERE symbol=? AND is_final=1 ORDER BY bar_end_ts DESC LIMIT ?",
            (symbol, days + 5)).fetchall()
    except sqlite3.Error:
        return False
    by_day: dict = {}
    for r in rows:
        by_day.setdefault(r["d"], r["close"])   # DESC 首行=当日最后 bar
    closes = [float(by_day[d]) for d in sorted(by_day) if by_day[d]]
    if len(closes) < days:
        return False
    try:
        return (closes[-1] / closes[-days] - 1) * 100 > limit_pct
    except (ZeroDivisionError, TypeError, ValueError):
        return False

def build_partitioned(conn: sqlite3.Connection, day: str = None, total: int = TOP_N,
                      issue_cap: int = 8, run_screen: bool = True) -> dict:
    """v130 候选三委员会：议题股(≤issue_cap) > 情报提名(≤5) > 量化补齐，总量恒 total。
    同票按优先级去重（议题>情报>量化）；已入库 note（deep 结果）按 symbol 保留，
    掉出池的删除。run_screen=False 供测试跳过全市场初筛。"""
    if day is None:
        day = latest_day(conn) or datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    if run_screen:
        screen(conn, day)
    quant: list = [(r["symbol"], r["note"]) for r in conn.execute(
        "SELECT symbol, note FROM candidate_list WHERE list_date=? AND source=?"
        " ORDER BY rank", (day, SRC)).fetchall()]
    prev: dict = {}
    for r in conn.execute("SELECT symbol, note FROM candidate_list WHERE list_date=?",
                          (day,)):
        prev[r["symbol"]] = r["note"]
    conn.execute("DELETE FROM candidate_list WHERE list_date=? AND source IN " + SRC_IN,
                 (day,))
    names: dict = {}
    for r in conn.execute("SELECT symbol, name FROM instrument"):
        names[r["symbol"]] = r["name"]
    final: list = []
    seen: set = set()

    def _merge(sym: str, seed: dict) -> dict:
        merged = dict(seed)
        old = prev.get(sym)
        if old:
            try:
                merged.update(json.loads(old))
            except ValueError:
                pass
        return merged

    try:
        for r in conn.execute("SELECT issue_id, title, symbol FROM tracked_issue"
                              " WHERE status='monitoring' AND symbol IS NOT NULL"):
            sym = _norm_symbol(r["symbol"])
            if sym and sym not in seen and len(final) < issue_cap:
                seen.add(sym)
                final.append((sym, ISSUE_SRC,
                              _merge(sym, {"name": names.get(sym, sym),
                                           "issue_id": r["issue_id"],
                                           "issue_title": r["title"]})))
    except sqlite3.Error:
        pass
    for sym, seed in _intel_picks(conn, day, limit=5):
        if sym not in seen and len(final) < total:
            seen.add(sym)
            seed = dict(seed)
            seed["name"] = names.get(sym, sym)
            final.append((sym, INTEL_SRC, _merge(sym, seed)))
    spiked = 0
    for sym, note in quant:
        if len(final) >= total:
            break
        if _recent_spike(conn, sym):
            spiked += 1
            continue
        if sym not in seen:
            seen.add(sym)
            try:
                base = json.loads(note or "{}")
            except ValueError:
                base = {}
            final.append((sym, SRC, _merge(sym, base)))
    for rank, (sym, src, note) in enumerate(final, start=1):
        conn.execute(
            "INSERT INTO candidate_list(list_date, source, symbol, rank, note)"
            " VALUES(?,?,?,?,?)",
            (day, src, sym, rank, json.dumps(note, ensure_ascii=False)))
    conn.commit()
    audit(conn, "candidate_partitioned", actor="nightly_screen",
          detail={"day": day, "total": len(final),
                  "issue": sum(1 for _, s, _ in final if s == ISSUE_SRC),
                  "intel": sum(1 for _, s, _ in final if s == INTEL_SRC),
                  "quant": sum(1 for _, s, _ in final if s == SRC)})
    return {"day": day, "total": len(final),
            "by_source": {s: sum(1 for _, ss, _ in final if ss == s) for s in SOURCES}}

def main() -> None:
    import sys
    conn = sqlite3.connect("/home/minds/yuritrade-data/assistant.db", timeout=60)
    conn.row_factory = sqlite3.Row
    top = int(sys.argv[sys.argv.index("--top") + 1]) if "--top" in sys.argv else TOP_N
    r = screen(conn, top=top)
    print(json.dumps(r, ensure_ascii=False))
    for row in conn.execute(
            "SELECT rank, symbol, substr(note,1,110) FROM candidate_list"
            " WHERE list_date=? AND source=? ORDER BY rank LIMIT 15", (r["day"], SRC)):
        print(f"  {row['rank']:>2}. {row['symbol']} {row[2]}")


if __name__ == "__main__":
    main()