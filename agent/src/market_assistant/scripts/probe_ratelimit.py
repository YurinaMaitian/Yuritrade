"""分钟源限流探针：测量连续抓取下的延迟、错误率和可见延迟。

跑法（仓库根，agent 环境）：
    python -m src.market_assistant.scripts.probe_ratelimit --symbol 600176 \
        --requests 60 --interval 3 --source em

判定参考：
- 429/空响应率 < 5% 且 p95 延迟稳定 → 该间隔可用（collect_live 默认间隔）
- 出现 Push2RateLimitError / 连续 empty → 降频或切源（MD-008）
"""

from __future__ import annotations

import argparse
import statistics
import time


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="600176")
    ap.add_argument("--requests", type=int, default=60)
    ap.add_argument("--interval", type=float, default=3.0,
                    help="请求间隔秒（要测的频率就设多少）")
    ap.add_argument("--source", default="em", choices=["em", "sina"])
    args = ap.parse_args()
    import akshare as ak

    lat, errs, empt = [], 0, 0
    fn = (lambda: ak.stock_zh_a_hist_min_em(
        symbol=args.symbol, period="1",
        start_date="2026-12-04 14:50:00", end_date="2026-12-04 15:00:00",
        adjust="")) if args.source == "em" else (
        lambda: getattr(ak, "stock_zh_a_hist_min_sina")(
            symbol=("sh" if args.symbol.startswith("6") else "sz") + args.symbol,
            period="1", adjust=""))
    print(f"限流探针：{args.source} 源，{args.requests} 次，间隔 {args.interval}s")
    for i in range(args.requests):
        t0 = time.time()
        try:
            df = fn()
            dt = time.time() - t0
            lat.append(dt)
            if df is None or len(df) == 0:
                empt += 1
                print(f"  [{i+1}] EMPTY ({dt:.2f}s)")
            elif i % 10 == 0:
                print(f"  [{i+1}] ok {len(df)} bars, {dt:.2f}s")
        except Exception as exc:
            errs += 1
            print(f"  [{i+1}] {type(exc).__name__}: {str(exc)[:80]}")
        time.sleep(args.interval)
    n_ok = len(lat)
    print(f"\n=== 结果 ===")
    print(f"成功 {n_ok}/{args.requests}，错误 {errs}，空响应 {empt}")
    if lat:
        print(f"延迟 p50={statistics.median(lat):.2f}s "
              f"p95={sorted(lat)[int(len(lat)*0.95)-1]:.2f}s max={max(lat):.2f}s")
    if errs + empt > args.requests * 0.05:
        print("⚠️ 错误/空响应率超 5%：该间隔不可用，降频或换源（MD-008）")
    else:
        print(f"✅ 间隔 {args.interval}s 可用，collect_live 可设为该值")


if __name__ == "__main__":
    main()
