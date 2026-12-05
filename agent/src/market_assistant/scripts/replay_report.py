"""R1 回放结果汇总：信号 / 成交 / 净值曲线 / LLM 用量。

用法：
  python -m src.market_assistant.scripts.replay_report
  python -m src.market_assistant.scripts.replay_report --db D:\replay\run-001\assistant-replay.db
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from ..db import open_db


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.environ.get("MARKET_ASSISTANT_DB"))
    args = ap.parse_args()
    if not args.db:
        raise SystemExit("请设 MARKET_ASSISTANT_DB 或 --db")
    conn = open_db(Path(args.db))

    print("=" * 64)
    print("信号（含溯源）")
    print("=" * 64)
    rows = conn.execute(
        "SELECT s.signal_id, s.symbol, s.direction, s.confidence, s.reasoning,"
        " s.created_at, d.title, d.source_url FROM signal s"
        " JOIN official_document d ON s.doc_id = d.doc_id"
        " ORDER BY s.created_at").fetchall()
    for r in rows:
        print(f"[{r['created_at'][:10]}] {r['symbol']} 方向{r['direction']}"
              f" 置信{r['confidence']}")
        print(f"    事件: {r['title']}")
        print(f"    理由: {r['reasoning'][:100]}")
        print(f"    证据: {r['source_url']}")
    if not rows:
        print("（无信号）")

    print()
    print("=" * 64)
    print("订单与成交")
    print("=" * 64)
    rows = conn.execute(
        "SELECT o.client_order_id, o.symbol, o.side, o.quantity, o.limit_price,"
        " o.status, o.signal_id FROM paper_order o ORDER BY o.created_at").fetchall()
    for r in rows:
        print(f"{r['client_order_id'][:24]:26s} {r['symbol']} {r['side']}"
              f" {r['quantity']}股 @ {r['limit_price']} [{r['status']}]"
              + (f" 信号={r['signal_id'][:8]}" if r['signal_id'] else ""))
    fills = conn.execute(
        "SELECT symbol, side, SUM(quantity) AS q, SUM(CAST(amount AS REAL)) AS amt,"
        " SUM(CAST(fee AS REAL)) AS fee FROM paper_fill GROUP BY symbol, side").fetchall()
    for f in fills:
        print(f"  合计: {f['symbol']} {f['side']} {f['q']}股"
              f" 金额{f['amt']:.2f} 费用{f['fee']:.2f}")

    print()
    print("=" * 64)
    print("净值曲线")
    print("=" * 64)
    navs = conn.execute(
        "SELECT at, nav, cash, positions_value FROM nav_snapshot ORDER BY at").fetchall()
    for n in navs:
        print(f"{n['at']}  NAV={n['nav']:>10s}  现金={n['cash']:>10s}"
              f"  市值={n['positions_value']:>10s}")

    print()
    print("=" * 64)
    print("LLM 用量")
    print("=" * 64)
    agg = conn.execute(
        "SELECT COUNT(*) AS n, SUM(ok) AS ok, SUM(CAST(cost_cny AS REAL)) AS cost"
        " FROM llm_analysis_run").fetchone()
    print(f"调用 {agg['n']} 次（成功 {agg['ok']}），记录费用 ¥{agg['cost']:.4f}"
          f"（TokenPlus 免费期间实际 ¥0）")
    leaks = conn.execute("SELECT COUNT(*) FROM replay_leak_audit").fetchone()[0]
    blocks = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE action='replay_eod_blocked'").fetchone()[0]
    print(f"泄漏 {leaks}，对账阻断 {blocks}")
    print()
    print("免责：R1 historical_replay — 不构成 P6 前向评审依据")


if __name__ == "__main__":
    main()
