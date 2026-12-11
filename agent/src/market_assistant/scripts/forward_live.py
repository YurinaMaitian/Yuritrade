"""R3 前向交易 CLI：周一开盘起持续运行（Ctrl+C 停止）。

用法（周日晚上先把 collect_live 挂起攒料，周一 09:15 前启动）：
  $env:MARKET_ASSISTANT_DB = "D:\replay\run-001\assistant-replay.db"
  python -m src.market_assistant.scripts.forward_live --symbols 600176,000823,515880 \
      --analyze --playbook big_yang --interval 30
"""

from __future__ import annotations

import argparse
import os
import socket
import sys

socket.setdefaulttimeout(15)   # v63：akshare/新浪连接级 hang 无超时也无异常，
                                 # 全局 TCP 兜底 15s；进程内其余网络操作均应有自身超时
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from ..broker.engine import BrokerEngine, PaperAccount
from ..live_review import LiveReview
from ..config import load_config
from ..db import open_db, utcnow
from ..forward import ForwardRunner, real_bar_source
from ..pipeline import ForwardLoop
from ..candidate_reload import candidate_hot_reload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", required=True)
    ap.add_argument("--analyze", action="store_true", help="盘前 LLM 事件分析")
    ap.add_argument("--playbook", choices=["", "big_yang"], default="")
    ap.add_argument("--interval", type=int, default=30, help="轮询秒数")
    ap.add_argument("--account-id", default="forward-main")
    ap.add_argument("--include-candidates", action="store_true",
                    help="把最近夜间候选清单的标的并入观察池（UNI 接线）")
    args = ap.parse_args()

    cfg = load_config()
    if not os.environ.get("MARKET_ASSISTANT_DB"):
        print("!! 未设置 MARKET_ASSISTANT_DB")
    conn = open_db(Path(os.environ.get("MARKET_ASSISTANT_DB",
                                      Path.home() / ".vibe-trading" / "assistant.db")))
    analyzer = None
    if args.analyze:
        from ..llm.analyzer import Analyzer
        from ..llm.client import openai_compatible_client
        analyzer = Analyzer(conn, call_llm=openai_compatible_client(),
                            daily_budget_cny=Decimal(str(cfg.llm.daily_budget_cny)),
                            model_env=("CHEAP_MODEL" if os.environ.get("CHEAP_MODEL") else "CHEAP_WORKER_MODEL"),   # v63.1：优先 legacy CHEAP_MODEL，缺省用规格 model_roles 的 CHEAP_WORKER_MODEL（此前解析出 None → ok=False 静默）
                            max_output_tokens=int(os.environ.get("MA_LLM_MAX_OUTPUT_TOKENS", cfg.llm.cheap_max_output_tokens)))   # v62：env 覆盖，防长输出截断
        print(f"LLM 分析：{cfg.replay.llm_mode}，日预算 ¥{cfg.llm.daily_budget_cny}")

    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    if args.include_candidates:
        rows = conn.execute(
            "SELECT DISTINCT symbol FROM candidate_list WHERE source='nightly_screen'"
            " AND list_date >= date('now','-3 day')").fetchall()
        for r in rows:
            s6 = r["symbol"][:6]
            if s6 not in symbols:
                symbols.append(s6)
        if rows:
            print(f"夜间候选并入观察池 +{len(rows)}: {symbols}")
    acct = PaperAccount(args.account_id, Decimal(str(cfg.paper.initial_cash)))
    engine = BrokerEngine(acct, max_order_volume_ratio=Decimal(str(cfg.paper.max_order_volume_ratio)),
                          order_ttl_minutes=int(cfg.paper.order_ttl_minutes))
    loop = ForwardLoop(conn, engine, cfg)
    fr = ForwardRunner(conn, cfg, engine, loop, analyzer=analyzer, playbook=args.playbook)
    src = real_bar_source(symbols, db_conn=conn)
    print(f"R3 前向启动：{symbols}，间隔 {args.interval}s；模拟交易，真实自动交易禁用")

    try:
        review = LiveReview(conn, analyzer, engine) if analyzer is not None else None
        _reload_state = {"day": ""}
        while fr.state.running:
            now = utcnow()
            day = now[:10]
            if analyzer is not None and now[11:16] >= "09:15" and now[11:16] < "09:30":
                n = fr.premarket_analysis(day, now, analyzer)
                if n:
                    print(f"[盘前] {day} 事件信号 {n} 个")
            bars = src()
            if bars:
                fr.note_prices(bars)
                fr.step(now, bars)
            if review is not None:
                try:
                    _rv = review.maybe_review(now)
                    if _rv != "skip":
                        review.maybe_cards(now)       # v72-MVP：解读卡跟随审议槽
                        review.maybe_review_package(now)   # v80：15:05 复盘包
                        review.maybe_screen(now)      # v85：15:10 夜间筛选→候选表
                        review.maybe_event_scan(now)  # v87：事件×候选碰撞扫描
                        review.maybe_triage(now)      # v97：影子分诊（MA_TRIAGE_LLM=1 开）
                    review.maybe_brief(now)
                    review.maybe_issue_summaries(now)  # v117c-1：议题滚动摘要日刷
                    review.maybe_position_guard(now)   # v136：手动持仓成本下浮护栏
                    review.maybe_rss(now)   # v152：RSS 一手源轮询
                    review.maybe_preopen(now)   # v122：盘前整合 8:30 / 深研 9:00
                    review.maybe_position_review(now)   # v202：持仓日研 8:30
                    candidate_hot_reload(conn, symbols, _reload_state, now)  # v123：9:05 候选热加载
                except Exception as exc:
                    print(f"[forward-live] live_review error: {exc}", file=sys.stderr)
            if fr.state.blocked:
                print("!! 状态阻断（对账/成绩单），暂停推进；检查审计后重启")
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("停止")
    print(f"会话 {fr.state.sessions} 天，Playbook 信号 {fr.state.playbook_signals}，"
          f"blocked={fr.state.blocked}")


if __name__ == "__main__":
    main()
