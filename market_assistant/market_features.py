"""盘中特征与 VOLUME_ANOMALY 唤醒（v79，2026-12-07）。

补齐盘中异动链路：分钟 bar（source='akshare_forward'）持续积累"同时段量分布"，
当日累计量 / 过去 N 日同时段累计量中位数 = rvol_cum（§8.2 口径）；超阈即产生
VOLUME_ANOMALY 唤醒（§22.2 唤醒源之一，确定性规则，不经 LLM）。

冷启动纪律：样本 < MA_WATCHER_MIN_SAMPLES（默认 5）日不告警、每日记一条 warming
审计——历史差一天就永远差一天，Watcher 越早接越早攒特征；不伪造、不静默。
"""
from __future__ import annotations

import os
import sqlite3
from statistics import median
from typing import Optional

from .db import audit

HISTORY_DAYS = int(os.environ.get("MA_WATCHER_HISTORY_DAYS", "20"))
MIN_SAMPLES = int(os.environ.get("MA_WATCHER_MIN_SAMPLES", "5"))
THRESHOLD = float(os.environ.get("MA_WATCHER_RVOL_THRESHOLD", "2.0"))
# v164 标定中：原 3.0 对持续高热板块系统性失聪（12-10 半导体 +4.84%/91亿流入，
# 全天 ratio 未过阈值、ANOMALY 从未开火实案）——终值由 watcher_near_miss 审计数据驱动，
# 不凭单次行情拍板；watcher 只唤醒不交易，阈值是研究参数不是策略参数
# v131：异常安静反向门（急跌后缩量的枯竭信号）+ quiet 留痕
QUIET_THRESHOLD = float(os.environ.get("MA_WATCHER_QUIET_THRESHOLD", "0.5"))


def rvol_cum(conn: sqlite3.Connection, symbol: str, ts: str,
             n: int = HISTORY_DAYS) -> dict:
    """当日截至 t 的累计量 / 过去 N 日同时段累计量中位数。

    ts 格式 'YYYY-MM-DDTHH:MM...'。返回 {today_cum, median_hist, samples, ratio}；
    样本不足时 ratio=None。"""
    day, t = ts[:10], ts[11:16]
    today_cum = conn.execute(
        "SELECT COALESCE(SUM(volume),0) FROM minute_bar"
        " WHERE symbol=? AND source='akshare_forward'"
        " AND substr(bar_end_ts,1,10)=? AND substr(bar_end_ts,12,5)<=?",
        (symbol, day, t)).fetchone()[0]
    hist = [r[0] for r in conn.execute(
        "SELECT SUM(volume) FROM minute_bar"
        " WHERE symbol=? AND source='akshare_forward'"
        " AND substr(bar_end_ts,1,10)<? AND substr(bar_end_ts,12,5)<=?"
        " GROUP BY substr(bar_end_ts,1,10) ORDER BY 1 DESC LIMIT ?",
        (symbol, day, t, n))]
    samples = len(hist)
    med = median(hist) if hist else None
    ratio = (today_cum / med) if (med and med > 0 and samples >= MIN_SAMPLES) else None
    return {"today_cum": today_cum, "median_hist": med, "samples": samples, "ratio": ratio}


def _already_fired(conn: sqlite3.Connection, symbol: str, day: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM market_wake_event WHERE symbol=? AND wake_reason='VOLUME_ANOMALY'"
        " AND created_at LIKE ?", (symbol, day + "%")).fetchone() is not None


def watcher_tick(conn: sqlite3.Connection, symbol: str, ts: str,
                 threshold: float = THRESHOLD) -> str:
    """forward step 每 bar 调用。返回 fired/warming/quiet/already_fired。"""
    day = ts[:10]
    if _already_fired(conn, symbol, day):
        return "already_fired"
    # v114.3：竞价豁免——当日 bar 数<3（含竞价首根）不评估，开盘第一根的
    # 量比/枯竭统计意义不足（12-09 六票齐鸣 DRYUP 实案）
    _nbars = conn.execute(
        "SELECT COUNT(*) FROM minute_bar WHERE symbol=? AND is_final=1"
        " AND bar_end_ts LIKE ?", (symbol, day + "%")).fetchone()[0]
    if _nbars < 3:
        return "warming"
    stats = rvol_cum(conn, symbol, ts)
    if stats["ratio"] is None:
        # 样本不足：每日至多一条 warming 审计（不刷屏），攒历史中
        audit(conn, "watcher_warming", actor="market_features",
              detail={"symbol": symbol, "samples": stats["samples"],
                      "min": MIN_SAMPLES, "day": day})
        return "warming"
    # v139.1：显式每日去重——emit 的幂等键含 bar_ts，逐 bar 都会"首次"，必须有日级闸
    def _fired_today(reason: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM market_wake_event WHERE symbol=? AND wake_reason=?"
            " AND wake_key LIKE ?", (symbol, reason, f"%|{day}")).fetchone() is not None
    if stats["ratio"] >= threshold and not _fired_today("VOLUME_ANOMALY"):
        from .market_watch import MarketWatcher, WakeEvent
        watcher = MarketWatcher(conn, run_id="live")
        watcher.emit(WakeEvent(symbol, "watcher", "VOLUME_ANOMALY", ts,
                               f"{symbol}|watcher|VOLUME_ANOMALY|{day}",
                               {"rvol_cum": round(stats["ratio"], 2),
                                "today_cum": stats["today_cum"],
                                "median_hist": stats["median_hist"],
                                "samples": stats["samples"]}))
        audit(conn, "volume_anomaly", actor="market_features",
              detail={"symbol": symbol, "rvol_cum": round(stats["ratio"], 2),
                      "today_cum": stats["today_cum"], "samples": stats["samples"],
                      "day": day})
        return "fired"
    if 1.5 <= stats["ratio"] < threshold:
        # v164 近失审计：1.5~阈值之间每天每标一条（标定数据；无此数据前阈值只能靠猜）
        day = ts[:10]
        already = conn.execute(
            "SELECT 1 FROM audit_log WHERE action='watcher_near_miss'"
            " AND detail_json LIKE ? AND detail_json LIKE ?",
            (f'%"symbol": "{symbol}"%', f'%"day": "{day}"%')).fetchone()
        if not already:
            audit(conn, "watcher_near_miss", actor="market_features",
                  detail={"symbol": symbol, "rvol": round(stats["ratio"], 3),
                          "threshold": threshold, "day": day})
        return "near_miss"
    if stats["ratio"] <= QUIET_THRESHOLD and not _fired_today("VOLUME_DRYUP"):
        # v131：恐慌后异常安静（缩量枯竭）——同样唤醒，风险与机会由审议裁决
        from .market_watch import MarketWatcher, WakeEvent
        watcher = MarketWatcher(conn, run_id="live")
        watcher.emit(WakeEvent(symbol, "watcher", "VOLUME_DRYUP", ts,
                               f"{symbol}|watcher|VOLUME_DRYUP|{day}",
                               {"rvol_cum": round(stats["ratio"], 2),
                                "today_cum": stats["today_cum"],
                                "median_hist": stats["median_hist"],
                                "samples": stats["samples"]}))
        audit(conn, "volume_dryup", actor="market_features",
              detail={"symbol": symbol, "rvol_cum": round(stats["ratio"], 2),
                      "day": day})
        return "fired"
    # v131：quiet 留痕（每标每日至多一条）——无操作=正确解但必须可审计
    try:
        seen = conn.execute(
            "SELECT 1 FROM audit_log WHERE action='watcher_quiet'"
            " AND detail_json LIKE ?", (f'%"day": "{day}"%',)).fetchone()
        if not seen:
            audit(conn, "watcher_quiet", actor="market_features",
                  detail={"symbol": symbol, "rvol_cum": round(stats["ratio"], 2),
                          "threshold": THRESHOLD, "day": day})
    except sqlite3.Error:
        pass
    return "quiet"
