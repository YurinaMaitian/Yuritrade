"""早盘急拉信号——morning_spike_t 影子版（v138）。

纪律：影子模式只记录不下单——D3 成本加倍门（2×滑点）下做T edge 大概率死，
须先攒信号样本+回放验收才允许升级下单版（v139 立项）。触发：早盘急拉≥2%
（以今开为锚）+ 拉升末段量缩背离（追高资金衰竭）。输出=漏斗 shadow_trigger
阶段+审计，工作台可见。"""
import sqlite3
from datetime import datetime, timedelta, timezone

from .db import audit

_TZ8 = timezone(timedelta(hours=8))


def _today_bars(conn: sqlite3.Connection, symbol: str, ts: str) -> list:
    day = ts[:10]
    return conn.execute(
        "SELECT bar_end_ts, open, high, low, close, volume FROM minute_bar"
        " WHERE symbol=? AND is_final=1 AND bar_end_ts LIKE ?"
        " ORDER BY bar_end_ts", (symbol, day + "%")).fetchall()


def check(conn: sqlite3.Connection, symbol: str, ts: str,
          gain_pct: float = 2.0, tail_n: int = 3, base_n: int = 6) -> str:
    """早盘急拉+量缩背离的影子检测。返回 fired/shadow_fired/quiet/no_data。"""
    _dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if _dt.tzinfo is None:
        local = _dt           # v138.1：裸时间串视为北京时间（防误判窗口）
    else:
        local = _dt.astimezone(_TZ8)
    hm = local.strftime("%H:%M")
    if hm < "09:35" or hm > "10:30":
        return "quiet"   # 只盯早盘窗口
    bars = _today_bars(conn, symbol, ts)
    if len(bars) < base_n + tail_n:
        return "no_data"
    try:
        opens = [float(b["open"]) for b in bars]
        highs = [float(b["high"]) for b in bars]
        vols = [int(b["volume"]) for b in bars]
    except (TypeError, ValueError):
        return "no_data"
    base_open = opens[0]
    peak = max(highs)
    if base_open <= 0 or (peak / base_open - 1) * 100 < gain_pct:
        return "quiet"
    tail_avg = sum(vols[-tail_n:]) / tail_n
    base_avg = sum(vols[-tail_n - base_n:-tail_n]) / base_n
    if base_avg <= 0 or tail_avg >= base_avg * 0.8:   # 量缩背离：末段量显著低于拉升段
        return "quiet"
    day = local.strftime("%Y-%m-%d")
    seen = conn.execute(
        "SELECT 1 FROM strategy_funnel_daily WHERE day=? AND symbol=? AND strategy_id=?"
        " AND stage='shadow_trigger'", (day, symbol, "morning_spike_t")).fetchone()
    if seen:
        return "shadow_fired"
    try:
        conn.execute(
            "INSERT INTO strategy_funnel_daily(day, strategy_id, symbol, stage, count)"
            " VALUES(?,?,?,?,1)"
            " ON CONFLICT(day, strategy_id, symbol, stage) DO UPDATE SET count=count+1",
            (day, "morning_spike_t", symbol, "shadow_trigger"))
    except sqlite3.Error:
        conn.execute(
            "INSERT OR IGNORE INTO strategy_funnel_daily(day, strategy_id, symbol,"
            " stage, count) VALUES(?,?,?,?,1)",
            (day, "morning_spike_t", symbol, "shadow_trigger"))
    conn.commit()
    audit(conn, "morning_spike_shadow", actor="morning_spike",
          detail={"symbol": symbol, "gain_pct": round((peak / base_open - 1) * 100, 2),
                  "tail_avg": tail_avg, "base_avg": base_avg, "day": day})
    return "fired"
