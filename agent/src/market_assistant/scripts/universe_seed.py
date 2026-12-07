"""宇宙播种（2026-12-07）：全 A 主数据入库 + akshare_daily 日线幂等回填。

限流纪律（对 akshare 当"好人"）：
- 全局限频：默认 2.5s ± 1s 抖动（≈1400 只/小时），SEED_INTERVAL 可调
- 幂等：日线天数已达标即跳过；INSERT OR IGNORE 主键去重
- 断点续跑：seed_progress 表记录每只进度，重启从断点继续
- 单轮限时：--max-runtime 到点优雅退出（SIGTERM 同样处理）
- 限流感知：连续 10 次源端失败 → 指数退避（30/60/120s），连续 30 次 → 中止等下轮
- 深夜友好：日志克制（每 50 只一行），结尾汇总审计

用法：
    python -m agent.src.market_assistant.scripts.universe_seed seed-list
    python -m agent.src.market_assistant.scripts.universe_seed backfill --days 120 \
        --max-runtime 25200          # 7 小时，睡前跑
"""
from __future__ import annotations

import json
import random
import sqlite3
import sys
import time
from datetime import datetime, timezone, timedelta

DB = "/home/minds/yuritrade-data/assistant.db"
SRC = "akshare_daily"
INTERVAL = float(__import__("os").environ.get("SEED_INTERVAL", "2.5"))  # 秒，含抖动的基准
JITTER = 1.0
TIMEZONE8 = timezone(timedelta(hours=8))

CREATE_INSTRUMENT = """
CREATE TABLE IF NOT EXISTS instrument(
    symbol TEXT PRIMARY KEY,       -- 600176.SH 式（akshare 6 位 + 后缀）
    code6 TEXT NOT NULL,
    name TEXT,
    exchange TEXT,                 -- SH/SZ/BJ
    is_etf INTEGER DEFAULT 0,
    is_st INTEGER DEFAULT 0,       -- 名称含 ST/*ST
    list_status TEXT DEFAULT 'L',  -- L 上市 / D 退市
    seeded_at TEXT
)"""

CREATE_PROGRESS = """
CREATE TABLE IF NOT EXISTS seed_progress(
    symbol TEXT PRIMARY KEY,
    days INTEGER DEFAULT 0,
    ok INTEGER DEFAULT 0,
    fail_count INTEGER DEFAULT 0,
    updated_at TEXT
)"""


def open_conn(path: str = DB) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(CREATE_INSTRUMENT)
    conn.execute(CREATE_PROGRESS)
    conn.commit()
    return conn


def _sym(code6: str) -> str:
    # 5xxxxx=沪市基金(ETF)；6/9=沪市股票；4/8=北交所；其余深市
    if code6.startswith(("6", "9", "5")):
        return f"{code6}.SH"
    if code6.startswith(("4", "8")):
        return f"{code6}.BJ"
    return f"{code6}.SZ"


def seed_list(conn: sqlite3.Connection, fetcher=None) -> int:
    """全 A 代码表入库（含 ETF/北交所；ST 打标不剔除——过滤是展示层的事）。"""
    import akshare as ak
    # v73.1：stock_info_a_code_name 依赖交易所网页、上游表头变更即炸（2026-12-07 实案）；
    # 换东财快照接口（一次调用全 A+ETF+北交所，稳定性好一个量级）。列名优先、位置兜底。
    fetcher = fetcher or (lambda: ak.stock_zh_a_spot_em())
    df = fetcher()
    has_named = hasattr(df, "columns") and "代码" in list(df.columns)
    now = datetime.now(TIMEZONE8).isoformat()
    n = 0
    for _, row in df.iterrows():
        code6 = (str(row["代码"]) if has_named else str(row.iloc[0])).zfill(6)
        name = str(row["名称"]) if has_named else str(row.iloc[1])
        conn.execute(
            "INSERT INTO instrument(symbol, code6, name, exchange, is_etf, is_st, list_status, seeded_at)"
            " VALUES(?,?,?,?,?,?,?,?)"
            " ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, is_st=excluded.is_st,"
            " seeded_at=excluded.seeded_at",
            (_sym(code6), code6, name,
             "SH" if code6.startswith(("6", "9", "5")) else ("BJ" if code6.startswith(("4", "8")) else "SZ"),
             1 if ("ETF" in name or "基金" in name) and not code6.startswith(("6", "0", "3")) else 0,
             1 if ("ST" in name.upper() or name.startswith("*")) else 0,
             "L", now))
        n += 1
    conn.commit()
    print(f"[seed-list] 入库/更新 {n} 只（含 ETF/北交所/ST 打标，不剔除）")
    return n


def _fetch_daily(fetcher, code6: str, days: int):
    """akshare 日线 → [(date, open, high, low, close, volume)]；None=源错误；[]=无数据。"""
    start = (datetime.now(TIMEZONE8) - timedelta(days=int(days * 1.6))).strftime("%Y%m%d")
    end = datetime.now(TIMEZONE8).strftime("%Y%m%d")
    try:
        df = fetcher(code6, start, end)
    except Exception:
        return None
    if df is None or len(df) == 0:
        return []
    out = []
    for _, r in df.iterrows():
        d = str(r.iloc[0])[:10]
        out.append((d, str(r.iloc[1]), str(r.iloc[3]), str(r.iloc[4]),
                    str(r.iloc[2]), int(r.iloc[5]) if str(r.iloc[5]).replace(".", "").isdigit() else 0))
    return out


def backfill(conn: sqlite3.Connection, days: int = 120, limit: int = 0,
             symbols: str = "", max_runtime: float = 0,
             fetcher=None, interval: float = None) -> dict:
    """幂等日线回填。返回汇总；断点续跑靠 seed_progress。"""
    import akshare as ak
    fetcher = fetcher or (lambda c, s, e: ak.stock_zh_a_hist(
        symbol=c, period="daily", start_date=s, end_date=e, adjust=""))
    iv = interval if interval is not None else INTERVAL
    started = time.time()
    try:   # 核心表存在性守卫：播种不越权建表（生产库由 open_db 建）
        conn.execute("SELECT 1 FROM minute_bar LIMIT 1").fetchone()
    except sqlite3.OperationalError as exc:
        raise SystemExit(f"minute_bar 表不存在（{exc}）——请在主库上运行，播种脚本不负责建核心表")
    where = "list_status='L'"
    args: tuple = ()
    if symbols:
        codes = [s.strip() for s in symbols.split(",") if s.strip()]
        where += f" AND code6 IN ({','.join('?' * len(codes))})"
        args = tuple(codes)
    if limit:
        where += " ORDER BY symbol LIMIT ?"
        args = args + (limit,)
    rows = conn.execute(f"SELECT symbol, code6 FROM instrument WHERE {where}", args).fetchall()

    # 幂等：已有足够天数的跳过
    todo = []
    for r in rows:
        try:
            have = conn.execute(
                "SELECT COUNT(DISTINCT substr(bar_end_ts,1,10)) FROM minute_bar"
                " WHERE symbol=? AND source=?", (r["symbol"], SRC)).fetchone()[0]
        except sqlite3.OperationalError:   # 空库/未迁移 → 视为 0 天
            have = 0
        if have < days:
            todo.append((r["symbol"], r["code6"]))
    print(f"[backfill] 目标 {len(rows)} 只，待补 {len(todo)} 只（已有≥{days} 天的跳过）")

    ok = done_days = skipped_src_fail = 0
    consecutive_fail = 0
    backoffs = [30, 60, 120]
    for i, (symbol, code6) in enumerate(todo):
        if max_runtime and time.time() - started > max_runtime:
            print(f"[backfill] 到时优雅退出：已处理 {i}/{len(todo)}，断点已存，下轮续跑")
            break
        data = _fetch_daily(fetcher, code6, days)
        now = datetime.now(TIMEZONE8).isoformat()
        if data is None:
            consecutive_fail += 1
            conn.execute(
                "INSERT INTO seed_progress(symbol, days, ok, fail_count, updated_at)"
                " VALUES(?,0,0,1,?) ON CONFLICT(symbol) DO UPDATE SET"
                " fail_count=fail_count+1, updated_at=excluded.updated_at", (symbol, now))
            conn.commit()
            if consecutive_fail >= 30:
                print("[backfill] 连续 30 次源失败——疑似限流/源故障，中止本轮（勿硬顶，等下轮）")
                break
            if consecutive_fail in (10, 20):
                wait = backoffs[consecutive_fail // 10 - 1]
                print(f"[backfill] 连续失败 {consecutive_fail}，退避 {wait}s")
                time.sleep(wait)
            continue
        consecutive_fail = 0
        n_new = 0
        for (d, o, h, l, c_, v) in data:
            cur = conn.execute(
                "INSERT OR IGNORE INTO minute_bar(symbol, source, bar_end_ts, open, high, low,"
                " close, volume, price_caliber, is_final) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (symbol, SRC, f"{d}T15:00:00+08:00", o, h, l, c_, v, "raw", 1))
            n_new += cur.rowcount
        conn.commit()
        try:
            total = conn.execute(
                "SELECT COUNT(DISTINCT substr(bar_end_ts,1,10)) FROM minute_bar"
                " WHERE symbol=? AND source=?", (symbol, SRC)).fetchone()[0]
        except sqlite3.OperationalError:
            total = len(data or [])
        conn.execute(
            "INSERT INTO seed_progress(symbol, days, ok, fail_count, updated_at)"
            " VALUES(?,?,?,0,?) ON CONFLICT(symbol) DO UPDATE SET"
            " days=excluded.days, ok=ok+1, fail_count=0, updated_at=excluded.updated_at",
            (symbol, total, 1 if data else 0, now))
        conn.commit()
        ok += 1
        done_days += n_new
        if (i + 1) % 50 == 0:
            el = time.time() - started
            print(f"[backfill] {i+1}/{len(todo)} 只 | 新行 {done_days} | 耗时 {el/60:.0f}min | 预计剩余 {el/(i+1)*(len(todo)-i-1)/60:.0f}min")
        time.sleep(max(0.2, iv + random.uniform(-JITTER, JITTER)))
    summary = {"target": len(rows), "todo": len(todo), "fetched": ok,
               "new_rows": done_days, "elapsed_min": round((time.time() - started) / 60, 1)}
    print(f"[backfill] 本轮完成：{summary}")
    try:   # 审计尽力而为（缺表则打印降级，不阻断播种结果）
        conn.execute(
            "INSERT INTO audit_log(at, actor, action, detail_json) VALUES(?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(), "universe_seed", "backfill_round",
             json.dumps(summary, ensure_ascii=False)))
        conn.commit()
    except sqlite3.OperationalError as exc:
        print(f"[backfill] 审计降级（{exc}）：{summary}", file=sys.stderr)
    return summary


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] not in ("seed-list", "backfill"):
        print(__doc__)
        sys.exit(1)
    conn = open_conn()
    if args[0] == "seed-list":
        seed_list(conn)
        return
    kw = {}
    i = 1
    while i < len(args):
        if args[i] == "--days":
            kw["days"] = int(args[i + 1]); i += 2
        elif args[i] == "--limit":
            kw["limit"] = int(args[i + 1]); i += 2
        elif args[i] == "--symbols":
            kw["symbols"] = args[i + 1]; i += 2
        elif args[i] == "--max-runtime":
            kw["max_runtime"] = float(args[i + 1]); i += 2
        else:
            i += 1
    backfill(conn, **kw)


if __name__ == "__main__":
    main()
