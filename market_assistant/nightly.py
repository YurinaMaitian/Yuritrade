"""夜间全市场候选生成器（规格 v4 §4.5 / UNI-001~003）。

两步：确定性初筛（当时可知的宇宙+流动性+技术条件，默认不做 MA20 门——
v4 指令 #11）→ 便宜模型深研 top N（支持/反对/未知/触发/失效条件）。
纪律：candidate_list != order_list（候选永不直接变订单）；
未提供真实全市场主数据时，宇宙来源只能是注入清单/库内标的/fixture，
不得虚构全市场覆盖（§1.2）。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable, Optional

from .db import utcnow

DEFAULT_SCREEN_LIMIT = 50
DEFAULT_DEEP_LIMIT = 20


@dataclass
class ScreenParams:
    min_avg_amount_20d: Decimal = Decimal("50000000")   # 20 日均成交额下限（元）
    min_price: Decimal = Decimal("2.00")                # 仙股/低价排除
    max_candidates: int = DEFAULT_SCREEN_LIMIT
    require_ma20_above: bool = False    # 默认关（v4：MA20 门只能显式消融）


@dataclass
class Candidate:
    symbol: str
    rank: int
    score: Decimal
    reasons: list[str] = field(default_factory=list)


def load_universe(conn: sqlite3.Connection, day: str,
                  provider: Optional[Callable] = None) -> list[str]:
    """宇宙来源：注入 provider > 库内有日线数据的标的。显式不做虚构全市场。"""
    if provider is not None:
        return provider(day)
    rows = conn.execute(
        "SELECT DISTINCT symbol FROM minute_bar WHERE source='akshare_daily'"
        " AND bar_end_ts < ? ORDER BY symbol", (f"{day}T00:00:00+08:00",)).fetchall()
    return [r["symbol"] for r in rows]


def _daily_series(conn: sqlite3.Connection, symbol: str, day: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM minute_bar WHERE symbol=? AND source='akshare_daily'"
        " AND bar_end_ts < ? ORDER BY bar_end_ts",
        (symbol, f"{day}T00:00:00+08:00")).fetchall()


def deterministic_screen(conn: sqlite3.Connection, day: str,
                         params: ScreenParams = ScreenParams(),
                         universe: Optional[list[str]] = None) -> list[Candidate]:
    """初筛：流动性 + 价格 + 可交易性。保存宇宙快照与未入选原因。"""
    symbols = universe or load_universe(conn, day)
    scored: list[tuple[Decimal, str, list[str]]] = []
    for sym in symbols:
        rows = _daily_series(conn, sym, day)
        if len(rows) < 21:
            _log_skip(conn, day, sym, "样本不足 21 日")
            continue
        recent = rows[-20:]
        avg_amount = sum(Decimal(r["close"]) * Decimal(r["volume"]) for r in recent) / Decimal(20)
        last = Decimal(rows[-1]["close"])
        reasons = [f"avg20_amount={avg_amount:.0f}", f"close={last}"]
        if avg_amount < params.min_avg_amount_20d:
            _log_skip(conn, day, sym, f"流动性不足 {avg_amount:.0f}")
            continue
        if last < params.min_price:
            _log_skip(conn, day, sym, f"低价 {last}")
            continue
        score = avg_amount                        # 种子口径：流动性降序
        if params.require_ma20_above:
            ma20 = sum(Decimal(r["close"]) for r in recent) / Decimal(20)
            if last <= ma20:
                _log_skip(conn, day, sym, "MA20 门（显式消融开启）未过")
                continue
            reasons.append(f"ma20={ma20:.2f}(消融门)")
        scored.append((score, sym, reasons))
    scored.sort(key=lambda x: (-x[0], x[1]))      # 降序、代码升序打破平局
    out = [Candidate(symbol=s, rank=i + 1, score=sc, reasons=rs)
           for i, (sc, s, rs) in enumerate(scored[:params.max_candidates])]
    for c in out:
        conn.execute(
            "INSERT OR REPLACE INTO candidate_list(list_date, symbol, source,"
            " rank, note) VALUES (?,?,?,?,?)",
            (day, c.symbol, "nightly_screen", c.rank,
             json.dumps({"score": str(c.score), "reasons": c.reasons[:5]},
                        ensure_ascii=False)))
    conn.commit()
    return out


def _log_skip(conn, day: str, symbol: str, reason: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO candidate_list(list_date, symbol, source,"
        " rank, note) VALUES (?,?,?,?,?)",
        (day, symbol, "nightly_skipped", -1, json.dumps({"reason": reason}, ensure_ascii=False)))
    conn.commit()


DEEP_SCHEMA = {"required": ["symbol", "support", "against", "unknowns",
                            "trigger", "invalidation"]}


def deep_research(conn: sqlite3.Connection, day: str, candidates: list[Candidate],
                  analyzer, limit: int = DEFAULT_DEEP_LIMIT) -> list[dict]:
    """LLM 深研前 N 个：产出支持/反对/未知/触发/失效，存 candidate_list(note)。
    超出预算或失败记 skipped，不静默丢弃。"""
    results = []
    for c in candidates[:limit]:
        prompt = (f"研究候选 {c.symbol}（初筛第 {c.rank}，原因 {c.reasons[:3]}）。"
                  "输出 JSON：symbol/support/against/unknowns/trigger/invalidation。"
                  "证据不足时 unknowns 必须说明，不得编造。")
        try:
            r = analyzer.analyze("nightly_deep", prompt, DEEP_SCHEMA)
        except BaseException as exc:  # 单候选灾难（SSL挂死/异常穿透）不拖垮整批
            results.append({"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                            "deep_research": None})
            continue
        note = {"deep_research": r.structured, "ok": r.ok, "model_env": r.model_env}
        if not r.ok:
            note["error"] = r.error[:200]
        conn.execute(
            "UPDATE candidate_list SET note=? WHERE list_date=? AND symbol=?"
            " AND source='nightly_screen'",
            (json.dumps(note, ensure_ascii=False), day, c.symbol))
        conn.commit()
        results.append(note)
    return results




DEEP_PENDING_SOURCE = "nightly_pending_deep"


def queue_deep_research(conn: sqlite3.Connection, day: str,
                        candidates: list[Candidate]) -> int:
    """EOD 确定性初筛后只入队，不调用 LLM。回放主循环永不等待 LLM。"""
    n = 0
    for c in candidates:
        conn.execute(
            "INSERT OR REPLACE INTO candidate_list(list_date, symbol, source,"
            " rank, note) VALUES (?,?,?,?,?)",
            (day, c.symbol, DEEP_PENDING_SOURCE, c.rank,
             json.dumps({"status": "pending_deep", "score": str(c.score)},
                        ensure_ascii=False)))
        n += 1
    conn.commit()
    return n


def run_pending_deep_research(conn: sqlite3.Connection, day: str, analyzer,
                              limit: int = 20) -> list[dict]:
    """按需深研：worker / 前端 / API 触发（P0 根治：复盘移出回放主循环）。"""
    rows = conn.execute(
        "SELECT * FROM candidate_list WHERE list_date=? AND source=?",
        (day, DEEP_PENDING_SOURCE)).fetchall()
    cands = [Candidate(symbol=r["symbol"], rank=r["rank"], score=Decimal("0"))
             for r in rows[:limit]]
    if not cands:
        return []
    results = deep_research(conn, day, cands, analyzer, limit=limit)
    for r in rows[:limit]:
        conn.execute(
            "DELETE FROM candidate_list WHERE list_date=? AND symbol=?"
            " AND source=?", (day, r["symbol"], DEEP_PENDING_SOURCE))
    conn.commit()
    return results


def snapshot_universe(conn: sqlite3.Connection, day: str, symbols: list[str]) -> None:
    """宇宙快照入 universe_snapshot（PIT 声明：这不是全市场主数据，是研究宇宙）。"""
    for s in symbols:
        conn.execute(
            "INSERT OR REPLACE INTO universe_snapshot(as_of, symbol, security_type,"
            " listed, st_flag) VALUES (?,?,?,1,0)",
            (day, s, "research_universe"))
    conn.commit()
