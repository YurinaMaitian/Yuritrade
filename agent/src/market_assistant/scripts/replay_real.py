r"""R1 真实数据回放 runner。

用法（用户本机，真实网络）：
  set MARKET_ASSISTANT_DB=D:\replay\run-001\assistant-replay.db
  set MARKET_ASSISTANT_CONFIG=D:\replay\run-001\market_assistant.yaml
  python -m src.market_assistant.scripts.replay_real --symbols 600176,000823 --start 2026-06-01 --end 2026-11-30

流程：真实交易日历入库 → cninfo 公告入库（保守可见时间）→ 未复权日线入库
→ 逐交易日 run_session → 汇总报告。LLM 分析接入点见 ANALYZE 开关。
"""

from __future__ import annotations

import argparse
import json
from decimal import Decimal
from pathlib import Path

from ..adapters import cninfo as cn
from ..adapters import quotes as q
from ..broker.engine import BrokerEngine, PaperAccount
from ..clock import DualClock
from ..config import AssistantConfig, load_config
from ..db import open_db, audit, utcnow, insert_calendar_day
from ..pipeline import ForwardLoop
from ..replay_driver import AnalysisDelayModel, ReplayBlocked, run_session
from ..replay_gateway import (ExperimentError, ReplayGateway, create_experiment,
                               finish_experiment)
from ..sources.collector import Collector
from ..timegate import TimeGate

SYMBOL_SUFFIX = {"6": ".SH", "0": ".SZ", "3": ".SZ", "5": ".SH"}


def load_real_calendar(conn) -> None:
    """从 akshare 导入真实交易日历（幂等）。

    akshare 1.20.45 起 tool_trade_date_hist_sina 更名为
    calendar_trade_date_hist_sina（列名也可能调整，取首列自适应）。
    """
    import akshare as ak
    fn = getattr(ak, "calendar_trade_date_hist_sina", None) or ak.tool_trade_date_hist_sina
    df = fn()
    date_col = df.columns[0]
    n = 0
    for _, row in df.iterrows():
        d = str(row[date_col])[:10]
        insert_calendar_day(conn, d, "cn_a", True, "sina")
        n += 1
    print(f"calendar: {n} trading days loaded")


def warmup_start(start: str) -> str:
    """MA20 需要 20 个交易日预热：往前推约 60 个自然日。"""
    from datetime import date, timedelta
    y, m, d = map(int, start.split("-"))
    return (date(y, m, d) - timedelta(days=60)).isoformat()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", required=True, help="逗号分隔六位代码")
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--account-id", default="replay-main")
    ap.add_argument("--tech-exit", action="store_true",
                    help="technical_baseline_v1：收盘跌破 MA20 退出（默认开）")
    ap.add_argument("--analyze", action="store_true",
                    help="接入真实 LLM 分析（费用计入回放库预算，默认关=规则模式）")
    args = ap.parse_args()

    cfg = load_config()
    db_path = Path(__import__("os").environ["MARKET_ASSISTANT_DB"])
    print(f"db: {db_path}")
    conn = open_db(db_path)
    analyzer = None
    if args.analyze:
        from src.market_assistant.llm.analyzer import Analyzer
        from src.market_assistant.llm.client import openai_compatible_client
        from decimal import Decimal as _D
        analyzer = Analyzer(conn, call_llm=openai_compatible_client(),
                            daily_budget_cny=_D("50"), model_env="CHEAP_MODEL",
                            max_output_tokens=int(cfg.llm.cheap_max_output_tokens))
        print(f"LLM 分析：structured_extraction_only，预算 ¥50/日（CHEAP_MODEL）")
    if conn.execute("SELECT COUNT(*) FROM trading_calendar").fetchone()[0] == 0:
        load_real_calendar(conn)
    gate = TimeGate(conn)

    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    interval = f"[{args.start},{args.end})"
    try:
        run_id = create_experiment(
            conn, interval, "r1-real",
            db_path=str(Path(__import__("os").environ["MARKET_ASSISTANT_DB"])),
            evidence_root="replay-evidence", budget_cny="50",
            account_id=args.account_id)
        print(f"experiment: {run_id}")
    except ExperimentError:
        # 同区间实验已存在（如前次运行中断）：复用而非重复创建
        row = conn.execute(
            "SELECT run_id, status FROM experiment_run WHERE replay_interval = ?"
            " AND mode = 'historical_replay' ORDER BY created_at DESC LIMIT 1",
            (interval,)).fetchone()
        if row is None:
            raise
        run_id = row["run_id"]
        print(f"reuse experiment: {run_id} (status={row['status']})")
    collector = Collector(conn)

    # 1) 公告入库（已完成标记的标的跳过，避免重跑重复请求/重复下载）
    for s6 in symbols:
        src_id = f"cninfo_{'sse' if s6.startswith('6') else 'szse'}"
        doc_n = conn.execute(
            "SELECT COUNT(*) FROM official_document WHERE source_id = ?",
            (src_id,)).fetchone()[0]
        if collector.get_checkpoint(src_id, "ingest_done") and doc_n > 0:
            print(f"{s6}: skip announcements ({doc_n} already ingested)")
            continue
        if doc_n == 0:
            print(f"{s6}: checkpoint/data mismatch ({doc_n} docs) — re-fetching")
        anns = cn.fetch_announcements(s6, args.start, args.end, column="sse" if s6.startswith("6") else "szse")
        print(f"{s6}: {len(anns)} announcements")
        ingested = 0
        for a in anns:
            try:
                content = cn.fetch_document(a)
                doc = cn.to_raw_document(a, content)
                res = collector.ingest(doc)
                vis = cn.visible_time(a.published_at, gate.is_session_open, gate.next_session)
                conn.execute("UPDATE official_document SET visible_at=? WHERE doc_id=?",
                             (vis, res.doc_id))
                conn.commit()
                ingested += 1
            except Exception as exc:                      # 单条失败不阻断批次
                audit(conn, "adapter_doc_failed", actor="runner",
                      detail={"url": a.full_url, "error": str(exc)[:200]})
        fails = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action='adapter_doc_failed'").fetchone()[0]
        print(f"{s6}: ingested {ingested}/{len(anns)} (failures total in db: {fails})")
        if ingested > 0:
            collector.set_checkpoint(src_id, "ingest_done", "1")
        else:
            print("!! 全部入库失败：查看 audit_log 的 adapter_doc_failed 明细")
    print("documents ingested")

    # 2) 行情入库（已有该标的日线则跳过，避免重复请求触发限流）
    for s6 in symbols:
        sym = s6 + SYMBOL_SUFFIX.get(s6[0], ".SH")
        have = conn.execute(
            "SELECT COUNT(*) FROM minute_bar WHERE symbol=? AND source='akshare_daily'",
            (sym,)).fetchone()[0]
        if have:
            print(f"{s6}: skip bars ({have} already ingested)")
            continue
        try:
            df = q.fetch_daily_bars(s6, warmup_start(args.start), args.end)
        except Exception as exc:
            raise SystemExit(
                f"行情接口失败（可能被限流）：{type(exc).__name__}: {exc}\n"
                f"请等待 5-10 分钟后重跑；已入库的数据会自动跳过。") from exc
        for b in q.df_to_bars(df, sym):
            conn.execute(
                "INSERT OR REPLACE INTO minute_bar(symbol, source, bar_end_ts, open, high,"
                " low, close, volume, price_caliber, is_final) VALUES (?,?,?,?,?,?,?,?, 'raw', 1)",
                (b.symbol, "akshare_daily", b.source_ts, str(b.open), str(b.high),
                 str(b.low), str(b.close), b.volume))
        conn.commit()
    print("bars ingested")

    # 诊断：文档可见时间分布（排查"零文档"问题）
    docs_dbg = conn.execute(
        "SELECT doc_id, published_at, visible_at FROM official_document ORDER BY published_at").fetchall()
    print(f"docs in db: {len(docs_dbg)}")
    for r in docs_dbg:
        print(f"  {r['doc_id'][:8]} published={r['published_at']} visible_at={r['visible_at']}")

    # 3) 回放主循环
    clock = DualClock(f"{args.start}T09:00:00+08:00",
                      wall_now=lambda: utcnow())
    acct = PaperAccount(args.account_id, Decimal(str(cfg.paper.initial_cash)))
    engine = BrokerEngine(acct, max_order_volume_ratio=Decimal(str(cfg.paper.max_order_volume_ratio)),
                          order_ttl_minutes=int(cfg.paper.order_ttl_minutes))
    CHASE = Decimal("0.002")
    loop = ForwardLoop(conn, engine, cfg)
    gw = ReplayGateway(conn, run_id, args.end, clock=clock)   # as_of 固定为区间末
    delay = AnalysisDelayModel(cfg.replay.analysis_delay_model_version, 30)

    day, sessions, blocked = args.start, 0, 0
    closes_hist: dict[str, list[Decimal]] = {}
    while day and day < args.end:
        bars = [b for b in conn.execute(
            "SELECT * FROM minute_bar WHERE bar_end_ts LIKE ? AND source='akshare_daily'",
            (f"{day}%",)).fetchall()]
        from ..broker.engine import Bar as B
        bar_objs = [B(symbol=r["symbol"], source_ts=r["bar_end_ts"], open=Decimal(r["open"]),
                      high=Decimal(r["high"]), low=Decimal(r["low"]), close=Decimal(r["close"]),
                      volume=r["volume"]) for r in bars]
        prices = {r["symbol"]: Decimal(r["close"]) for r in bars}
        blocked_today = False
        from src.market_assistant.db import set_virtual_now
        set_virtual_now(f"{day}T09:00:00+08:00")
        try:
            run_session(conn, gw, clock, engine, loop, day, bar_objs, prices,
                        delay=delay, next_session=gate.next_session(day),
                        analyzer=analyzer, history_closes=closes_hist,
                        apply_technical_exit=True, chase_pct=CHASE)
        except ReplayBlocked as exc:
            blocked_today = True
            blocked += 1
            print(f"BLOCKED {day}: {exc}")
        finally:
            for sym, px in prices.items():
                closes_hist.setdefault(sym, []).append(px)
            if not blocked_today:
                sessions += 1
        if blocked_today:
            break
        day = gate.next_session(day)
    from src.market_assistant.db import clear_virtual_now
    clear_virtual_now()
    finish_experiment(conn, run_id, "done" if blocked == 0 else "blocked")

    # 4) 汇总
    navs = conn.execute("SELECT at, nav FROM nav_snapshot ORDER BY at").fetchall()
    llm_ok = conn.execute("SELECT COUNT(*) FROM llm_analysis_run WHERE ok=1").fetchone()[0]
    llm_fail = conn.execute("SELECT COUNT(*) FROM llm_analysis_run WHERE ok=0").fetchone()[0]
    if args.analyze and llm_ok == 0 and llm_fail > 0:
        print("!! LLM 分析全部失败——检查 CHEAP_MODEL / OPENAI_BASE_URL / OPENAI_API_KEY 环境变量")
    report = {
        "run_id": run_id, "sessions": sessions, "blocked": blocked,
        "final_nav": navs[-1]["nav"] if navs else None,
        "llm_ok": llm_ok, "llm_fail": llm_fail,
        "leak_count": conn.execute("SELECT COUNT(*) FROM replay_leak_audit").fetchone()[0],
        "eod_blocks": conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action='replay_eod_blocked'").fetchone()[0],
        "disclaimer": "R1 historical_replay — 不构成 P6 前向评审依据；样本与偏差见手册",
    }
    out = Path("replay-report.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
