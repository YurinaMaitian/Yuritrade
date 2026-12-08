"""夜间筛选器（v93，2026-12-08）：全 A 日线候选生成——"agent 自选关注股"的水泵。

两段式（§4.5）：确定性初筛全市场 → top N 写核心表 candidate_list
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
        "SELECT MAX(list_date) FROM candidate_list WHERE source=?", (SRC,)).fetchone()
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


def deep_research(conn: sqlite3.Connection, analyzer, day: str = None,
                  limit: int = 20) -> dict:
    if day is None:
        day = latest_day(conn)
    if not day:
        return {"error": "no_list"}
    items = conn.execute(
        "SELECT symbol, rank, note FROM candidate_list"
        " WHERE list_date=? AND source=? ORDER BY rank LIMIT ?",
        (day, SRC, limit)).fetchall()
    done = failed = skipped = 0
    for it in items:
        try:
            reasons = json.loads(it["note"] or "{}")
        except ValueError:
            reasons = {}
        if "deep" in reasons:
            skipped += 1
            continue
        try:
            prompt = (
                f"你是卖方研究助理。标的：{it['symbol']}（当日初筛入选，rank {it['rank']}）。"
                "基于你的公开知识输出 JSON：support(≤3)/against(≤3)/unknowns/"
                "tomorrow_triggers(≤3)/invalidations(≤2)。不编造实时数据，不知道进 unknowns。")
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
        reasons["deep"] = result.structured or {}
        conn.execute(
            "UPDATE candidate_list SET note=? WHERE list_date=? AND symbol=? AND source=?",
            (json.dumps(reasons, ensure_ascii=False), day, it["symbol"], SRC))
        conn.commit()
        done += 1
    summary = {"day": day, "deep_done": done, "failed": failed, "skipped": skipped}
    audit(conn, "candidate_deep_research", actor="nightly_screen", detail=summary)
    return summary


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
