"""史料准备器（Archive Builder 层，规格 §21.2 A 进程）。

唯一允许联网抓取历史行情的入口；Simulation Runner（replay_minute）从此
不访问网络。抓取遵守限流，写入共享主库后由回放以冻结只读方式消费。

用法：
  python -m src.market_assistant.scripts.prepare_interval --symbols 600176,000823,515880 \
      --start "2026-11-02 09:30" --end "2026-12-04 15:00"
"""
from __future__ import annotations

import argparse
import os
from decimal import Decimal
from pathlib import Path

from ..adapters import quotes as q
from ..db import open_db, utcnow

SYMBOL_SUFFIX = {"6": ".SH", "0": ".SZ", "3": ".SZ", "5": ".SH"}


def warmup_start(start: str) -> str:
    from datetime import date, timedelta
    y, m, d = map(int, start.split("-"))
    return (date(y, m, d) - timedelta(days=60)).isoformat()


def fetch_minutes(conn, s6: str, start: str, end: str) -> int:
    """分钟线入库（东财→新浪回退，单标的失败不拖垮整批）。"""
    sym = s6 + SYMBOL_SUFFIX.get(s6[0], ".SH")
    covered = conn.execute(
        "SELECT COUNT(*) FROM minute_bar WHERE symbol=? AND source='akshare_minute'"
        " AND bar_end_ts LIKE ?", (sym, f"{start[:10]}%")).fetchone()[0]
    if covered:
        print(f"{s6}: skip minute ({start[:10]} covered)")
        return 0
    import akshare as ak
    prefix = "sh" if s6[0] in ("6", "5") else "sz"
    try:
        df = ak.stock_zh_a_hist_min_em(symbol=s6, period="1", start_date=start,
                                       end_date=end, adjust="")
        src = "em"
    except Exception:
        _fn = getattr(ak, "stock_zh_a_hist_min_sina", None) or getattr(ak, "stock_zh_a_minute")
        try:
            df = _fn(symbol=prefix + s6, period="1", adjust="")
        except TypeError:
            df = _fn(symbol=prefix + s6, period="1")
        s_key, e_key = start.replace("/", "-")[:16], end.replace("/", "-")[:16]
        tcol = df.columns[0]
        df = df[(df[tcol].astype(str) >= s_key) & (df[tcol].astype(str) <= e_key)]
        src = "sina"
    if df is None or len(df) == 0:
        print(f"{s6}: 无分钟数据（ETF 可能不被该接口支持）")
        return 0
    cols = {c.lower(): c for c in df.columns}
    tcol = cols.get("时间") or cols.get("time") or cols.get("datetime") or cols.get("day")
    n = 0
    for _, row in df.iterrows():
        t = str(row[tcol]).replace("/", "-")
        if "T" not in t and " " in t:
            t = t.replace(" ", "T") + "+08:00"
        elif "+" not in t:
            t += "+08:00"
        conn.execute(
            "INSERT OR REPLACE INTO minute_bar(symbol, source, bar_end_ts, open, high,"
            " low, close, volume, price_caliber, is_final) VALUES (?,?,?,?,?,?,?,?, 'raw', 1)",
            (sym, "akshare_minute", t,
             str(row[cols.get("open") or cols.get("开盘")]),
             str(row[cols.get("high") or cols.get("最高")]),
             str(row[cols.get("low") or cols.get("最低")]),
             str(row[cols.get("close") or cols.get("收盘")]),
             int(row[cols.get("volume") or cols.get("成交量")])))
        n += 1
    conn.commit()
    print(f"{s6}: minute bars ingested {n} ({src})")
    return n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", required=True)
    ap.add_argument("--start", required=True, help='如 "2026-11-02 09:30"')
    ap.add_argument("--end", required=True)
    args = ap.parse_args()
    db_path = Path(os.environ.get("MARKET_ASSISTANT_DB",
                                 Path.home() / ".vibe-trading" / "assistant.db"))
    print(f"db: {db_path}")
    conn = open_db(db_path)
    if conn.execute("SELECT COUNT(*) FROM trading_calendar").fetchone()[0] == 0:
        print("交易日历为空：从 akshare 导入（sina）…")
        import akshare as ak
        from ..db import insert_calendar_day
        df = ak.calendar_trade_date_hist_sina()
        for _, row in df.iterrows():
            insert_calendar_day(conn, str(row[df.columns[0]])[:10], "cn_a", True, "sina")
        conn.commit()
        print(f"calendar: {len(df)} days")
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    for s6 in symbols:
        try:
            dfw = q.fetch_daily_bars(s6, warmup_start(args.start[:10]), args.end[:10])
            sym0 = s6 + SYMBOL_SUFFIX.get(s6[0], ".SH")
            n = 0
            for bw in q.df_to_bars(dfw, sym0):
                conn.execute(
                    "INSERT OR REPLACE INTO minute_bar(symbol, source, bar_end_ts, open,"
                    " high, low, close, volume, price_caliber, is_final)"
                    " VALUES (?,?,?,?,?,?,?,?, 'raw', 1)",
                    (sym0, "akshare_daily", bw.source_ts, str(bw.open), str(bw.high),
                     str(bw.low), str(bw.close), bw.volume))
                n += 1
            conn.commit()
            print(f"{s6}: daily bars {n}（含 60 天预热）")
        except Exception as exc:
            print(f"{s6}: 日线预热失败 {type(exc).__name__}: {str(exc)[:80]}")
        try:
            fetch_minutes(conn, s6, args.start, args.end)
        except Exception as exc:
            from ..db import audit
            audit(conn, "prepare_fetch_failed", actor="archive_builder",
                  detail={"symbol": s6, "error": str(exc)[:200]})
            print(f"{s6}: 分钟抓取失败已审计，跳过")
    print("史料准备完成；现在可离线运行回放（runner 不再联网）")


if __name__ == "__main__":
    main()
