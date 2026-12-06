"""日线历史预取（部署前必读，§4.4/MD-001）。

回答"agent 自己选股需要看日线"的问题：不给 MCP——确定性预取 +
按需补取缓存才是规格路径（§24：MCP 只作异步研究工具，不进热路径；
爬虫不得自行判断模式后查库，§0#16）。

用法（仓库根，agent 环境）：
    python -m src.market_assistant.scripts.prepare_daily_history \
        --symbols 600176,000823,515880 --days 60 --interval 2.0

设计：
- 幂等：daily_bar 主键 (symbol, date) 冲突跳过，重跑只补缺口
- 限速：每标的间隔 sleep（东财对陌生 IP 极易限流，见 probe_ratelimit）
- 未复权硬约束（adjust=""，成交路径只允许 raw）
- 全市场夜间候选的前置：--symbols-file 每行一个代码可批量
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path


def ensure_daily_history(conn: sqlite3.Connection, symbol6: str,
                         days: int = 60, loader=None,
                         sleep_s: float = 2.0) -> int:
    """按需补取单标的近 N 日日线到 minute_bar（source=akshare_daily，
    与 prepare_interval 同路径，replay/strategy 的 pb_daily 天然可读）；
    返回新写入条数。缓存命中（已覆盖区间）则零请求——这是"MCP 自选自存"
    的确定性替代：夜间候选/策略跑前先调本函数补料，而非临时联网。
    """
    from datetime import date, timedelta
    from ..adapters import quotes as q
    end = date.today().isoformat()
    start = (date.today() - timedelta(days=int(days * 1.6))).isoformat()
    sym0 = symbol6 + (".SH" if symbol6[0] in "56" else ".SZ")
    have = conn.execute(
        "SELECT COUNT(*) FROM minute_bar WHERE symbol=? AND source=?"
        " AND bar_end_ts>=?",
        (sym0, "akshare_daily", f"{start}T00:00:00+08:00")).fetchone()[0]
    if have >= days * 0.8:                     # 覆盖足够：纯缓存命中
        return 0
    ld = loader or q.fetch_daily_bars
    df = ld(symbol6, start, end)
    n = 0
    for bw in q.df_to_bars(df, sym0):
        conn.execute(
            "INSERT OR REPLACE INTO minute_bar(symbol, source, bar_end_ts, open,"
            " high, low, close, volume, price_caliber, is_final)"
            " VALUES (?,?,?,?,?,?,?,?, 'raw', 1)",
            (sym0, "akshare_daily", bw.source_ts, str(bw.open), str(bw.high),
             str(bw.low), str(bw.close), int(bw.volume)))
        n += 1
    conn.commit()
    if sleep_s > 0:
        time.sleep(sleep_s)
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="", help="逗号分隔 6 位代码")
    ap.add_argument("--symbols-file", default=None, help="每行一个代码的文件")
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--interval", type=float, default=2.0,
                    help="每标的间隔秒（先跑 probe_ratelimit 实测再定）")
    ap.add_argument("--db", default=os.environ.get("MARKET_ASSISTANT_DB", ""))
    args = ap.parse_args()
    if not args.db:
        print("需要 --db 或 MARKET_ASSISTANT_DB"); return 1
    syms = [s.strip() for s in args.symbols.split(",") if s.strip()]
    if args.symbols_file:
        syms += [l.strip() for l in Path(args.symbols_file).read_text().splitlines()
                 if l.strip() and not l.startswith("#")]
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    import src.market_assistant.db as ma_db
    conn = ma_db.open_db(Path(args.db))
    total_new = 0
    for i, s in enumerate(syms):
        try:
            n = ensure_daily_history(conn, s, args.days, sleep_s=args.interval)
            total_new += n
            print(f"[{i+1}/{len(syms)}] {s} 新写入 {n} 条")
        except Exception as exc:
            print(f"[{i+1}/{len(syms)}] {s} 失败: {type(exc).__name__}: {str(exc)[:80]}")
    conn.close()
    print(f"完成：{len(syms)} 个标的，新写入 {total_new} 条日线")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
