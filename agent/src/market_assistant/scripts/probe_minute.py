"""分钟线可用性探针：确认免费源对给定区间的分钟数据覆盖深度。

用法：python -m src.market_assistant.scripts.probe_minute --symbol 600176
"""
from __future__ import annotations

import argparse


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="600176")
    args = ap.parse_args()
    import akshare as ak
    print("探测东财分钟接口（stock_zh_a_hist_min_em）对 600176 的历史深度...")
    for start, end, label in [
        ("2026-11-01 09:30:00", "2026-11-30 15:00:00", "2026-11 整月"),
        ("2026-12-01 09:30:00", "2026-12-04 15:00:00", "2026-12 近一周"),
    ]:
        try:
            df = ak.stock_zh_a_hist_min_em(symbol=args.symbol, period="1",
                                           start_date=start, end_date=end, adjust="")
            src_name = "东财"
        except Exception:
            prefix = "sh" if args.symbol.startswith("6") else "sz"
            _fn = getattr(ak, "stock_zh_a_hist_min_sina", None) or getattr(ak, "stock_zh_a_minute")
            try:
                df = _fn(symbol=prefix + args.symbol, period="1", adjust="")
            except TypeError:
                df = _fn(symbol=prefix + args.symbol, period="1")
            df = df[(df[df.columns[0]].astype(str) >= start.replace("/", "-")[:16])
                    & (df[df.columns[0]].astype(str) <= end.replace("/", "-")[:16])]
            src_name = "新浪(回退)"
        try:
            n = len(df)
            if n:
                print(f"  {label}: {n} 根分钟线（{src_name}，{df.iloc[0, 0]} ~ {df.iloc[-1, 0]}）")
            else:
                print(f"  {label}: 0 根（该区间无分钟数据）")
        except Exception as exc:
            print(f"  {label}: 失败 {type(exc).__name__}: {str(exc)[:80]}")
    print("结论：能覆盖到哪段，分钟回放就跑哪段。")


if __name__ == "__main__":
    main()
