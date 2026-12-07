"""分钟历史回填（v79.1）：sina 分钟线历史预填 akshare_forward。

背景：v79 的盘中特征（rvol 同时段分布）默认要等 forward 实盘积累 ~5 个交易日。
本脚本把 sina 分钟历史（ak.stock_zh_a_minute）预填进 minute_bar——同源自同口径，
Watcher 明天即可开火，不用等冷启动。幂等 INSERT OR IGNORE，可反复跑补新数据。

用法：
    python -m agent.src.market_assistant.scripts.backfill_minutes 600176.SH,000823.SZ,515880.SH
"""
from __future__ import annotations

import sys
import time

DB = "/home/minds/yuritrade-data/assistant.db"
SRC = "akshare_forward"   # 与 forward 实盘采集同源同口径（均为 sina 分钟线）


def backfill_minutes(conn, symbols: str, fetcher=None, sleep_s: float = 2.0) -> dict:
    import akshare as ak
    # v79.2：1.20.46 更名 stock_zh_a_minute → stock_zh_a_hist_min_sina（与日线同款），
    # 新旧名防御兼容
    _min_fn = getattr(ak, "stock_zh_a_hist_min_sina", None) or ak.stock_zh_a_minute
    fetcher = fetcher or (lambda s: _min_fn(symbol=s, period="1"))
    done = skipped_rows = 0
    for sym in [s.strip() for s in symbols.split(",") if s.strip()]:
        code6 = sym.split(".")[0]
        prefix = "sh" if sym.endswith("SH") else "sz"
        try:
            df = fetcher(f"{prefix}{code6}")
        except Exception as exc:
            print(f"[minutes] {sym} 拉取失败：{exc}", file=sys.stderr)
            continue
        if df is None or len(df) == 0:
            print(f"[minutes] {sym} 无数据", file=sys.stderr)
            continue
        cols = {str(c).lower(): i for i, c in enumerate(df.columns)}
        def pick(*names, pos):
            for nm in names:
                if nm in cols:
                    return cols[nm]
            return pos
        i_d = pick("day", "datetime", "时间", pos=0)
        i_o = pick("open", "开盘", pos=1)
        i_h = pick("high", "最高", pos=2)
        i_l = pick("low", "最低", pos=3)
        i_c = pick("close", "收盘", pos=4)
        i_v = pick("volume", "成交量", pos=5)
        n_new = 0
        for _, r in df.iterrows():
            day = str(r.iloc[i_d]).replace("/", "-")
            if " " not in day:      # 无时间分量 → 日线型数据，不该进分钟表
                continue
            ts = day.replace(" ", "T") + "+08:00"
            try:
                vol = int(float(r.iloc[i_v]))
            except (TypeError, ValueError):
                vol = 0
            cur = conn.execute(
                "INSERT OR IGNORE INTO minute_bar(symbol, source, bar_end_ts, open, high, low,"
                " close, volume, price_caliber, is_final) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (sym, SRC, ts, str(r.iloc[i_o]), str(r.iloc[i_h]), str(r.iloc[i_l]),
                 str(r.iloc[i_c]), vol, "raw", 1))
            n_new += cur.rowcount
        conn.commit()
        print(f"[minutes] {sym} 新填 {n_new} 根（共 {len(df)} 根历史）")
        done += 1
        skipped_rows += n_new
        time.sleep(sleep_s)
    return {"symbols": done, "new_bars": skipped_rows}


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    import sqlite3
    from .universe_seed import open_conn
    conn = open_conn(DB)
    try:
        conn.execute("SELECT 1 FROM minute_bar LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        raise SystemExit("minute_bar 不存在——请在主库运行")
    print(backfill_minutes(conn, sys.argv[1]))


if __name__ == "__main__":
    main()
