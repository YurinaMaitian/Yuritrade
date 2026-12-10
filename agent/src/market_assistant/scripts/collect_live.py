"""实时采集 CLI（R2 shadow）。

用法：
  # 持续采集（默认 5 分钟一轮，安静时段频率）
  python -m src.market_assistant.scripts.collect_live --symbols 600176,000823,515880 --analyze

  # 单轮测试（抓完就退，验证链路）
  python -m src.market_assistant.scripts.collect_live --symbols 600176 --once

  # 高频模式（交易时段 30 秒一轮）
  python -m src.market_assistant.scripts.collect_live --symbols 600176,000823,515880 --analyze --interval 30
"""

from __future__ import annotations

import argparse
import os
from decimal import Decimal
from pathlib import Path

from ..adapters import cninfo as cn
from ..config import load_config
from ..db import open_db, utcnow
from ..live_collector import LiveCollector
from ..sources.collector import Collector


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", required=True, help="逗号分隔六位代码")
    ap.add_argument("--analyze", action="store_true", help="接 LLM 结构化分析")
    ap.add_argument("--interval", type=int, default=300, help="轮询秒数")
    ap.add_argument("--once", action="store_true", help="单轮退出")
    ap.add_argument("--since", default="2026-12-01", help="开始日期（断点续采起点）")
    args = ap.parse_args()

    cfg = load_config()
    if not os.environ.get("MARKET_ASSISTANT_DB"):
        print("!! 未设置 MARKET_ASSISTANT_DB，使用默认库（与回放库不互通）")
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
        print(f"calendar: {len(df)} days")
    analyzer = None
    if args.analyze:
        from ..llm.analyzer import Analyzer
        from ..llm.client import openai_compatible_client
        analyzer = Analyzer(conn, call_llm=openai_compatible_client(),
                            daily_budget_cny=Decimal(str(cfg.llm.daily_budget_cny)),
                            model_env=cfg.llm.cheap_model_env,
                            max_output_tokens=int(cfg.llm.cheap_max_output_tokens))
        print(f"LLM 分析：{cfg.replay.llm_mode}，日预算 ¥{cfg.llm.daily_budget_cny}")

    symbols = [(s.strip(), "sse" if s.strip().startswith(("6", "5")) else "szse")
               for s in args.symbols.split(",") if s.strip()]

    # v180 自动行情池：每轮把 参数 ∪ 自选 ∪ 模拟持仓 ∪ 真实持仓 ∪ 当日候选 并入采集列表，
    # 池子自己长——消灭"买了新票系统就瞎"类人工维护（588170 手工加 unit 是最后一次）。
    def _to_code6(sym: str):
        s = (sym or "").strip().upper().replace(".SH", "").replace(".SZ", "")
        return s if s else None

    def _pool_symbols(base):
        pool = {s for s, _ in base}
        def _add(rows):
            for (sym,) in rows:
                c6 = _to_code6(sym)
                if c6 and c6[0] in "03568":
                    pool.add(c6)
        for q in (
            "SELECT symbol FROM user_watch",
            "SELECT DISTINCT symbol FROM position_lot",
            "SELECT DISTINCT symbol FROM real_trade WHERE confirmed_at IS NOT NULL",
            "SELECT symbol FROM candidate_list WHERE list_date = (SELECT MAX(list_date) FROM candidate_list)",
        ):
            try:
                _add(conn.execute(q).fetchall())
            except Exception:
                pass   # 表不存在/迁移未跑：该层并集跳过（SRC-008 隔离）
        return [(s, "sse" if s.startswith(("6", "5")) else "szse") for s in sorted(pool)]
    lc = LiveCollector(conn, cfg, Collector(conn), analyzer)
    print(f"实时采集启动：{[s for s, _ in symbols]}，间隔 {args.interval}s（Ctrl+C 停止）")
    try:
        if args.once:
            for s6, col in symbols:
                n = lc.tick(s6, col, args.since)
                print(f"{s6}: 新文档 {n}")
        else:
            # v180：动态池主循环（等价 lc.run，但每轮重算池）
            while not lc._stop:
                dyn = _pool_symbols(symbols)
                if [s for s, _ in dyn] != [s for s, _ in symbols]:
                    print(f"行情池自动扩展：{[s for s, _ in dyn]}", flush=True)
                    symbols = dyn
                for s6, col in symbols:
                    if lc._stop:
                        break
                    lc.tick(s6, col, args.since)
                lc.sleep(args.interval)
    except KeyboardInterrupt:
        print("停止")
    print(f"统计：轮询 {lc.stats.polls}，新文档 {lc.stats.new_docs}，快推 {lc.stats.pushed}，"
          f"分析 {lc.stats.analyzed}，错误 {lc.stats.errors}")


if __name__ == "__main__":
    main()
