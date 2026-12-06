"""分钟级回放 runner（市长模式）：逐分钟撮合 + 事件驱动分析 + 可配速播放。

用法：
  python -m src.market_assistant.scripts.replay_minute --symbols 600176 \
      --start "2026-12-01 09:30" --end "2026-12-04 15:00" --analyze --pace 0.1

--pace 0.1 表示每根分钟 bar 暂停 0.1 秒（市长观赛速度）；设 0 全速。
分钟数据先经 probe_minute 确认覆盖区间。
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from ..adapters import quotes as q
from ..broker.engine import Bar, BrokerEngine, PaperAccount
from ..clock import DualClock
from ..config import AssistantConfig, load_config
from ..db import audit, open_db, utcnow
from ..pipeline import ForwardLoop
from ..replay_analysis import analyze_document
from ..replay_driver import ReplayBlocked
from ..replay_gateway import ReplayGateway, create_experiment, finish_experiment
from ..sources.collector import Collector
from ..timegate import TimeGate

SYMBOL_SUFFIX = {"6": ".SH", "0": ".SZ", "3": ".SZ", "5": ".SH"}


def fetch_minutes(conn, s6: str, start: str, end: str) -> int:
    sym = s6 + SYMBOL_SUFFIX.get(s6[0], ".SH")
    covered = conn.execute(
        "SELECT COUNT(*) FROM minute_bar WHERE symbol=? AND source='akshare_minute'"
        " AND bar_end_ts LIKE ?", (sym, f"{start[:10]}%")).fetchone()[0]
    if covered:
        have = conn.execute(
            "SELECT COUNT(*) FROM minute_bar WHERE symbol=? AND source='akshare_minute'",
            (sym,)).fetchone()[0]
        print(f"{s6}: skip minute bars ({have} ingested, {start[:10]} covered)")
        return have
    import akshare as ak
    prefix = "sh" if s6[0] in ("6", "5") else "sz"   # 6=沪股 5=沪ETF 0/3=深
    try:
        df = ak.stock_zh_a_hist_min_em(symbol=s6, period="1", start_date=start,
                                       end_date=end, adjust="")
        source = "em"
    except Exception:
        # 东财 push2 限流时回退新浪分钟接口（不同主机；返回最近若干天，按区间过滤）
        print(f"{s6}: eastmoney 分钟限流/失败，回退新浪接口")
        _fn = getattr(ak, "stock_zh_a_hist_min_sina", None) or getattr(ak, "stock_zh_a_minute")
        try:
            df = _fn(symbol=prefix + s6, period="1", adjust="")
        except TypeError:
            df = _fn(symbol=prefix + s6, period="1")
        source = "sina"
    if df is None or len(df) == 0:
        print(f"{s6}: 新浪无该标的分钟数据（ETF 可能不被该接口支持），跳过")
        return 0
    cols = {c.lower(): c for c in df.columns}
    tcol = cols.get("时间") or cols.get("time") or cols.get("datetime") or cols.get("day")
    if tcol is None:
        print(f"{s6}: 无法识别时间列 {list(df.columns)}，跳过")
        return 0
    def px(k):
        c = cols.get(k) or cols.get({"open": "开盘", "high": "最高", "low": "最低",
                                     "close": "收盘", "volume": "成交量"}.get(k, k))
        return c
    if source == "sina":
        s_key = start.replace("/", "-")[:16]
        e_key = end.replace("/", "-")[:16]
        df = df[(df[tcol].astype(str) >= s_key) & (df[tcol].astype(str) <= e_key)]
    n = 0
    for _, row in df.iterrows():
        t = str(row[tcol]).replace("/", "-")
        if "T" not in t and " " in t:
            t = t.replace(" ", "T") + "+08:00"
        conn.execute(
            "INSERT OR REPLACE INTO minute_bar(symbol, source, bar_end_ts, open, high,"
            " low, close, volume, price_caliber, is_final) VALUES (?,?,?,?,?,?,?,?, 'raw', 1)",
            (sym, "akshare_minute", t, str(row[px("open")]), str(row[px("high")]),
             str(row[px("low")]), str(row[px("close")]), int(row[px("volume")])))
        n += 1
    conn.commit()
    print(f"{s6}: minute bars ingested {n}")
    return n


def _virtual_minutes(ts: str) -> int:
    """虚拟时间当日累计分钟（09:30 起算，跨午休不重置，仅用于取模触发）。"""
    hh, mm = int(ts[11:13]), int(ts[14:16])
    mins = hh * 60 + mm
    return mins - 9 * 60 - 30          # 09:30 -> 0


def _trader_periodic_review(conn, engine, symbols, ts, interval_minutes, trader_fn,
                            run_id) -> int:
    """盘中定期审议：对当日有活动 EntryPlan/持仓的标的做一轮 PERIODIC_REVIEW。

    纪律：wake_key = symbol + periodic + feature_hash 去重（同一状态不重复
    审议）；NO_CHANGE 直接跳过；预算超支跳过 + 告警审计；LLM 输出只允许
    APPROVE（维持现有计划）或 VETO（撤单，记 agent_rejected）。
    返回实际审议次数。
    """
    from ..market_watch import MarketWatcher
    from ..db import audit, utcnow
    import json as _json
    watcher = MarketWatcher(conn, run_id)
    n = 0
    for sym in symbols:
        # 当日该标的是否有未成交/活动中的计划（无则 NO_CHANGE，不审议）
        act = conn.execute(
            "SELECT COUNT(*) FROM market_wake_event WHERE run_id = ? AND"
            " wake_key LIKE ? AND created_at >= ?",
            (run_id, sym + "%", ts[:10])).fetchone()[0]
        plans = conn.execute(
            "SELECT COUNT(*) FROM signal WHERE symbol = ? AND run_id IS ?"
            " AND status = 'active'", (sym, run_id)).fetchone()[0]
        if act == 0 and plans == 0:
            continue
        from ..market_watch import WakeEvent
        ev = WakeEvent(symbol=sym, strategy_id="trader_periodic",
                       wake_reason="PERIODIC_REVIEW", bar_ts=ts,
                       wake_key=f"{sym}|trader_periodic|PERIODIC_REVIEW|{ts[:16]}",
                       detail={"interval_minutes": interval_minutes})
        wid = watcher.emit(ev)
        if wid is None:
            continue                    # 重复唤醒抑制（AGT-008）
        # 预算熔断（与 analyzer.py 的日额度检查同源：llm_analysis_run）
        bud = conn.execute("SELECT budget_cny FROM experiment_run WHERE run_id = ?",
                           (run_id,)).fetchone()
        used = conn.execute(
            "SELECT COALESCE(SUM(CAST(cost_cny AS REAL)),0) FROM llm_analysis_run"
            " WHERE run_id = ?", (run_id,)).fetchone()[0]
        if bud and Decimal(str(used)) >= Decimal(str(bud["budget_cny"])):
            audit(conn, "llm_budget_exceeded", actor="trader_periodic",
                  detail={"symbol": sym, "at": ts})
            continue
        # 极简 DecisionContext + rendered 提示词（§22.4 基准精简版；
        # trader_fn 真实签名是 (ctx, rendered)，单参数调用会 TypeError）
        ctx = {"symbol": sym, "virtual_now": ts, "wake_reason": "PERIODIC_REVIEW",
               "interval_minutes": interval_minutes,
               "active_plans": plans, "recent_wakes": act}
        rendered = (
            "你是 TraderResearchAgent，只负责审议已有入场计划，不是下单器。\n"
            f"标的:{sym};虚拟时间:{ts};唤醒原因:PERIODIC_REVIEW"
            f"(每{interval_minutes}分钟定期审议)。\n"
            f"当前活动计划数:{plans};近期唤醒:{act}。\n"
            "只输出 JSON（不要任何其他文字）:"
            '{"agent_action":"APPROVE"|"VETO"|"NO_DECISION",'
            '"reason":"一句话理由"}。'
            "VETO=否决并撤单;NO_DECISION=维持现状或无实质变化。"
            "不得发明价格/数量/新计划。"
        )
        try:
            verdict = trader_fn(ctx, rendered)
        except BaseException as exc:    # 护栏：审议失败不得杀死 runner
            audit(conn, "trader_periodic_failed", actor="trader_periodic",
                  detail={"symbol": sym, "error": str(exc)[:200], "at": ts})
            continue
        n += 1
        if isinstance(verdict, dict):
            _v = str(verdict.get("agent_action", "")).upper()
        else:
            _v = str(verdict or "").upper()   # 测试 fake 直接返回字符串
        if _v.startswith("VETO") or "否决" in str(verdict):
            conn.execute(
                "UPDATE signal SET status = 'agent_rejected' WHERE symbol = ?"
                " AND run_id IS ? AND status = 'active'", (sym, run_id))
            audit(conn, "trader_periodic_veto", actor="trader",
                  detail=_json.dumps({"symbol": sym, "at": ts}, ensure_ascii=False))
            try:
                from ..notifications.push_render import (
                    CHANNEL_OPS, render_decision_push, route_channel)
                from ..notifications.outbox import enqueue as _enq
                _reason = str(verdict.get("reason", "")) if isinstance(verdict, dict) else str(verdict)
                _t, _b = render_decision_push(conn, sym, "VETO", None, None,
                                              reason_text=_reason[:100])
                _enq(conn, route_channel("p1", actionable=False), _t, _b,
                     dedup_key=f"pveto:{run_id}:{sym}:{ts[11:16]}", priority="p1")
                _t2, _b2 = render_decision_push(conn, sym, "VETO", None, None,
                                                reason_text=_reason[:100])
                _enq(conn, CHANNEL_OPS, _t2, _b2,
                     dedup_key=f"pveto-ops:{run_id}:{sym}:{ts[11:16]}", priority="p2")
            except Exception:
                pass
    conn.commit()
    return n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", required=True)
    ap.add_argument("--start", required=True, help='如 "2026-12-01 09:30"')
    ap.add_argument("--end", required=True)
    ap.add_argument("--analyze", action="store_true")
    ap.add_argument("--pace", type=float, default=0.0, help="每分钟的播放暂停秒数")
    ap.add_argument("--rerun", action="store_true",
                    help="重跑：独立账户 + 允许重新分析（同一区间再观赛用）")
    ap.add_argument("--mode", choices=["historical_pit", "synthetic_stress"],
                    default="historical_pit", help="模拟实验室模式（v3 §13.3）")
    ap.add_argument("--synthetic", default=None,
                    help="合成事件清单 JSON：[{kind,symbol,visible_at,payload},...]")
    ap.add_argument("--playbook", choices=["", "big_yang"], default="",
                    help="接入价格行为 Playbook（big_yang=大阳不破确定性策略）")
    ap.add_argument("--trader", action="store_true",
                    help="Agent 轨消融：Playbook 信号须经 Trader LLM 审议（对照组不加）")
    ap.add_argument("--trader-interval", type=int, default=0,
                    help="Trader 定期审议间隔（虚拟分钟，0=仅事件触发）")
    ap.add_argument("--run-id", default=None,
                    help="复用已创建的实验（API/Worker 拉起路径；不再新建/作废）")
    ap.add_argument("--account-id", default="minute-main")
    args = ap.parse_args()

    cfg = load_config()
    import os
    db_path = Path(os.environ["MARKET_ASSISTANT_DB"])
    print(f"db: {db_path}")
    conn = open_db(db_path)

    analyzer = None
    if args.analyze:
        from ..llm.analyzer import Analyzer
        from ..llm.client import openai_compatible_client
        from ..model_roles import resolve as _resolve_role
        analyzer = Analyzer(conn, call_llm=openai_compatible_client(),
                            daily_budget_cny=Decimal("50"),
                            model_env=_resolve_role(conn, "cheap_worker") or "CHEAP_MODEL",
                            max_output_tokens=int(cfg.llm.cheap_max_output_tokens))
        print("LLM 分析：structured_extraction_only")

    start_iso = args.start.replace(" ", "T") + (":00+08:00" if len(args.start) == 16 else "")
    end_iso = args.end.replace(" ", "T") + (":00+08:00" if len(args.end) == 16 else "")

    def merge_minute_and_daily(c, start, end):
        """按日混合粒度：某天有分钟用分钟，无则用日线补齐（SIM-005 诚实声明）。
        区间严格 [start, end)：超限数据不得进入回放。"""
        mins = c.execute("SELECT * FROM minute_bar WHERE source='akshare_minute'"
                         " AND bar_end_ts >= ? AND bar_end_ts < ?", (start, end)).fetchall()
        day_keys = {(r["bar_end_ts"][:10], r["symbol"]) for r in mins}
        days = [r for r in c.execute(
            "SELECT * FROM minute_bar WHERE source='akshare_daily'"
            " AND bar_end_ts >= ? AND bar_end_ts < ?", (start, end)).fetchall()
            if (r["bar_end_ts"][:10], r["symbol"]) not in day_keys]
        bars = list(mins) + days
        bars.sort(key=lambda r: (r["bar_end_ts"], r["symbol"]))
        return bars, len(days)

    bars_all, n_daily = merge_minute_and_daily(conn, start_iso, end_iso)
    DAILY_MODE = False   # 按日混合后无全局日线模式（保留引用兼容）
    if bars_all and n_daily:
        print(f"[粒度] 按日混合：分钟 {len(bars_all) - n_daily} 根 + 日线补齐 {n_daily} 根"
              f"（无分钟的日子按日线撮合，SIM-005）")
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    # A2/ARC：运行进程不访问实时网络。数据准备归 scripts/prepare_interval.py（Archive Builder 层）。
    if not bars_all:
        raise SystemExit(
            "区间内无冻结史料（分钟/日线均无）。按规格 §21.2，运行进程不联网抓取——\n"
            "请先执行史料准备（Archive Builder 层）：\n"
            "  python -m src.market_assistant.scripts.prepare_interval "
            "--symbols <codes> --start \"<YYYY-MM-DD HH:MM>\" --end \"<...>\"")
    symbols = sorted({r["symbol"][:6] for r in bars_all})


    interval = f"[{args.start[:10]},{args.end[:10]})"
    sim_mode = "synthetic_stress" if args.mode == "synthetic_stress" else "historical_pit"
    if args.run_id:
        # API/Worker 拉起：复用已创建实验，事件已入库，不新建不作废
        run_id = args.run_id
        account_id = args.account_id
    if args.rerun and not args.run_id:
        # 同模式同区间旧实验作废让位（按解析区间比对，兼容旧格式的区间串）
        from ..replay_gateway import intervals_overlap
        for r in conn.execute(
                "SELECT run_id, replay_interval FROM experiment_run"
                " WHERE mode=? AND status IN ('created','running')",
                (sim_mode,)).fetchall():
            try:
                if not intervals_overlap(r["replay_interval"], interval):
                    continue
            except Exception:
                continue
            conn.execute("UPDATE experiment_run SET status='superseded' WHERE run_id=?",
                         (r["run_id"],))
            from ..db import audit as _a
            _a(conn, "experiment_superseded", actor="runner",
               detail={"old": r["run_id"], "reason": "rerun"})
        conn.commit()
    import uuid as _uuid
    _suffix = _uuid.uuid4().hex[:8] if args.rerun else ""
    account_id = f"{args.account_id}-{_suffix}" if _suffix else args.account_id
    if not args.run_id:
        run_id = create_experiment(
            conn, interval,
            f"minute-{args.mode}" + ("-rerun" if args.rerun else ""),
            db_path=str(db_path), evidence_root="replay-evidence", budget_cny="50",
            account_id=account_id, mode=sim_mode)
    conn.execute("UPDATE experiment_run SET simulation_mode=? WHERE run_id=?",
                 (sim_mode, run_id))
    conn.commit()
    if args.synthetic and not args.run_id:   # run_id 模式：事件已在库中
        import json as _json
        from ..synthetic import SyntheticEvent, plan_events
        plan = [SyntheticEvent(kind=e["kind"], symbol=e["symbol"],
                               visible_at=e["visible_at"], payload=e.get("payload", {}))
                for e in _json.load(open(args.synthetic, encoding="utf-8"))]
        plan_events(conn, run_id, plan)
        print(f"synthetic: {len(plan)} events planned")
    account_id = f"{args.account_id}-{run_id[:8]}" if args.rerun else args.account_id

    clock = DualClock(args.start.replace(" ", "T") + ":00+08:00",
                      wall_now=lambda: utcnow())
    import json as _json
    _params = {}
    if run_id:
        _rp = conn.execute("SELECT run_params FROM experiment_run WHERE run_id=?",
                           (run_id,)).fetchone()
        if _rp and _rp["run_params"]:
            try:
                _params = _json.loads(_rp["run_params"])
            except Exception:
                _params = {}
    initial_cash = Decimal(str(_params.get("initial_cash") or cfg.paper.initial_cash))
    acct = PaperAccount(account_id, initial_cash)
    engine = BrokerEngine(acct, max_order_volume_ratio=Decimal("0.05"),
                          order_ttl_minutes=int(cfg.paper.order_ttl_minutes))
    CHASE = Decimal("0.002")   # 信号单追价 0.2%（成交率研究参数，实验内固定）
    # A3/§17：实验私有账户库（独立 database per run）。订单/成交/净值只进私有库，
    # 收盘后 sync 展示副本回主库（前端/审计从主库读）。
    exp_conn = None
    if run_id:
        row_db = conn.execute("SELECT db_path FROM experiment_run WHERE run_id=?",
                              (run_id,)).fetchone()
        exp_path = Path(row_db["db_path"]) if row_db and row_db["db_path"] else \
            db_path.with_name(db_path.stem + f".{run_id[:8]}.db")
        exp_path.parent.mkdir(parents=True, exist_ok=True)
        exp_conn = open_db(exp_path)
        conn.execute("UPDATE experiment_run SET db_path=? WHERE run_id=?",
                     (str(exp_path), run_id))
        conn.commit()
        print(f"实验私有库: {exp_path}")
    loop = ForwardLoop(conn, engine, cfg, account_conn=exp_conn)
    gw = ReplayGateway(conn, run_id, args.end.replace(" ", "T") + ":00+08:00", clock=clock)
    collector = Collector(conn)

    analyzed_ids: set[str] = set()
    trader_fn = None
    if args.trader:
        from ..llm.client import openai_compatible_client
        _call = openai_compatible_client()
        def trader_fn(ctx, rendered):
            # §22.12：Trader 用 trader_fast 角色（env TRADER_FAST_MODEL，
            # 缺省回落 CHEAP_MODEL）；角色绑定记录落库可审计。
            from ..model_roles import resolve as _resolve_role
            role_model = _resolve_role(conn, "trader_fast") or "CHEAP_MODEL"
            out, _ = _call(role_model, rendered, 800)
            return out
        print("Trader Agent 轨：ON（LLM 审议仅引用 EntryPlan）")
    # 按分钟时间轴推进

    current_day = None
    prices = {}
    pb_agg = {}
    pb_daily = {}
    from ..daily_features import market_context
    if args.playbook:
        from ..playbook_bigyang import DailyBar
        for s6 in symbols:
            sym0 = s6 + SYMBOL_SUFFIX.get(s6[0], ".SH")
            rows = conn.execute(
                "SELECT * FROM minute_bar WHERE symbol=? AND source='akshare_daily'"
                " AND bar_end_ts < ? ORDER BY bar_end_ts", (sym0, start_iso)).fetchall()
            pb_daily[sym0] = [DailyBar(x["bar_end_ts"][:10], Decimal(x["open"]),
                                      Decimal(x["high"]), Decimal(x["low"]),
                                      Decimal(x["close"]), int(x["volume"]))
                             for x in rows]
    if args.playbook:
        from ..playbook_bigyang import DailyBar
        for s6 in symbols:
            sym = s6 + SYMBOL_SUFFIX.get(s6[0], ".SH")
            rows = conn.execute(
                "SELECT * FROM minute_bar WHERE symbol=? AND source='akshare_daily'"
                " AND bar_end_ts < ? ORDER BY bar_end_ts", (sym, start_iso)).fetchall()
            pb_daily[sym] = [DailyBar(x["bar_end_ts"][:10], Decimal(x["open"]),
                                      Decimal(x["high"]), Decimal(x["low"]),
                                      Decimal(x["close"]), int(x["volume"]))
                             for x in rows]
    from ..db import set_virtual_now, clear_virtual_now
    from ..market_watch import MarketWatcher
    watcher = MarketWatcher(conn, run_id)   # ORCH-002：行情独立唤醒，非纯事件驱动
    n_wakes = 0
    class _Box: v = None
    _last_review = _Box()
    for r in bars_all:
        ts = r["bar_end_ts"]
        day = ts[:10]
        clock.advance_to(ts)
        set_virtual_now(ts)
        # 每 5 分钟虚拟时间一次定期审议（无实质变化记 NO_CHANGE，不重复唤醒）
        _slot = ts[11:16]
        if _slot[-1] in ("0", "5") and getattr(_last_review, "v", None) != _slot + day:
            _wid = watcher.periodic_review(ts, interval_minutes=5)
            if _wid:
                n_wakes += 1
        # Trader 定期审议（§22.2 PERIODIC_REVIEW；interval=0 关闭；wake_key
        # 去重防重复烧钱；预算熔断跳过并告警。LLM 只能维持/否决已有
        # EntryPlan，绝不自由定价）。
        if args.trader and args.trader_interval > 0 and trader_fn is not None:
            _vmin = _virtual_minutes(ts)
            if _vmin % args.trader_interval == 0:
                _trader_periodic_review(
                    conn, engine, symbols, ts, args.trader_interval,
                    trader_fn, run_id)
            _last_review.v = _slot + day          # 回放内全部 created_at 用虚拟时间
        # 状态守卫：取消立即生效、暂停真正挂起。原无条件 UPDATE 会把
        # cancelled 覆写回 running，产生幽灵实验永久占用区间（RPL-009 误挡）。
        _st = conn.execute("SELECT status FROM experiment_run WHERE run_id=?",
                           (run_id,)).fetchone()
        if _st is None:
            print(f"[runner] {run_id} 实验记录不存在，终止回放")
            break
        if _st["status"] == "cancelled":
            print(f"[runner] {run_id} 已被用户取消，终止回放")
            break
        while _st["status"] == "paused":
            time.sleep(1.0)
            conn.commit()
            _st = conn.execute("SELECT status FROM experiment_run WHERE run_id=?",
                               (run_id,)).fetchone()
            if _st is None or _st["status"] == "cancelled":
                break
        if _st is None or _st["status"] == "cancelled":
            break
        # 心跳：仅在 created/paused 时认领为 running；已 running 则幂等空操作，
        # 绝不覆写 cancelled。
        conn.execute(
            "UPDATE experiment_run SET status='running' WHERE run_id=?"
            " AND status IN ('created','paused')", (run_id,))
        conn.execute(
            "INSERT OR REPLACE INTO system_metric(name, at, value_json) VALUES"
            " ('runner_virtual_now', ?, ?)",
            (run_id, json.dumps({"virtual_now": ts, "wall_at": utcnow()},
                                 ensure_ascii=False)))
        conn.commit()
        if current_day != day:
            if current_day is not None:
                if args.playbook:
                    _playbook_day(conn, engine, loop, pb_daily, pb_agg, current_day)
                _eod(conn, loop, current_day, engine, prices)
            current_day = day
            prices = {}
            pb_agg = {}
            print(f"--- {day} ---")
        b = Bar(symbol=r["symbol"], source_ts=ts, open=Decimal(r["open"]),
                high=Decimal(r["high"]), low=Decimal(r["low"]),
                close=Decimal(r["close"]), volume=int(r["volume"]))
        prices[r["symbol"]] = Decimal(r["close"])
        if args.playbook:
            a = pb_agg.setdefault(r["symbol"], {"o": Decimal(r["open"]),
                                                "h": Decimal(r["open"]),
                                                "l": Decimal(r["open"]),
                                                "c": Decimal(r["close"]), "v": 0})
            a["h"] = max(a["h"], Decimal(r["high"])); a["l"] = min(a["l"], Decimal(r["low"]))
            a["c"] = Decimal(r["close"]); a["v"] += int(r["volume"])
        # 事件驱动：当前时点可见且未分析的文档
        docs = gw.documents(
            "visible_at <= ? AND doc_id NOT IN (%s)"
            % ",".join("?" * len(analyzed_ids)) if analyzed_ids else "visible_at <= ?",
            (ts, *analyzed_ids) if analyzed_ids else (ts,))
        for d in docs:
            if d["doc_id"] in analyzed_ids:
                continue
            analyzed_ids.add(d["doc_id"])
            if analyzer:
                from ..daily_features import market_context as _mc
                sym_ctx = d.get("symbol") or None
                if sym_ctx is None:
                    m = conn.execute(
                        "SELECT DISTINCT symbol FROM quote_snapshot LIMIT 1").fetchone()
                    sym_ctx = m["symbol"] if m else "600176.SH"
                rows_ctx = conn.execute(
                    "SELECT close, volume FROM minute_bar WHERE symbol=? AND source='akshare_daily'"
                    " AND bar_end_ts < ? ORDER BY bar_end_ts LIMIT 250",
                    (sym_ctx, f"{day}T00:00:00+08:00")).fetchall()
                if len(rows_ctx) >= 20:
                    d["market_ctx"] = _mc([Decimal(r["close"]) for r in rows_ctx],
                                          [int(r["volume"]) for r in rows_ctx], day)
                sid = analyze_document(conn, d, analyzer, cfg,
                                       allow_reanalysis=args.rerun, run_id=run_id)
                if sid:
                    loop.on_signal(sid, day, b.close, decision_ts=clock.virtual_now(),
                                   chase_pct=CHASE)
        # 合成事件到点释放（与行情同一虚拟时间轴）
        from ..synthetic import due_events, apply_rumor, apply_halt
        for ev in due_events(conn, run_id, ts):
            try:   # 单事件失败不得杀死 runner（否则状态假 running 卡死）
                if ev["kind"] == "rumor":
                    apply_rumor(conn, ev, collector, analyzer, cfg, engine, loop,
                                day, clock.virtual_now(), run_id=run_id)
                elif ev["kind"] == "halt":
                    apply_halt(conn, ev, engine, prices)
                elif ev["kind"] in ("limit_up", "limit_down"):
                    if b.symbol == ev["symbol"]:
                        setattr(b, "limit_up" if ev["kind"] == "limit_up" else "limit_down",
                                b.close)   # 下一根 bar 起撮合层拒单（PT-002）
            except Exception as exc:
                from ..db import audit as _a2
                _a2(conn, "synthetic_apply_failed", actor="runner",
                    detail={"kind": ev["kind"], "error": str(exc)[:200]})
        engine.on_bar(b, day)
        if args.pace:
            time.sleep(args.pace)
    if current_day:
        if args.playbook:
            _playbook_day(conn, engine, loop, pb_daily, pb_agg, current_day)
        _eod(conn, loop, current_day, engine, prices)
    clear_virtual_now()
    if exp_conn is not None and exp_conn is not conn:
        _sync_account_to_main(exp_conn, conn, account_id)
    finish_experiment(conn, run_id, "done")
    nav = conn.execute("SELECT nav FROM nav_snapshot ORDER BY at DESC LIMIT 1").fetchone()
    report = {"run_id": run_id, "final_nav": nav["nav"] if nav else None,
              "minutes": len(bars_all),
              "leak_count": conn.execute("SELECT COUNT(*) FROM replay_leak_audit").fetchone()[0],
              "llm_ok": conn.execute("SELECT COUNT(*) FROM llm_analysis_run WHERE ok=1").fetchone()[0],
              "periodic_reviews": n_wakes,
              "scorecard_status": _scorecard_status(conn, run_id),
              "disclaimer": "R1 minute replay — historical_replay"}
    Path("minute-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps(report, ensure_ascii=False, indent=1))


def _scorecard_status(conn, run_id):
    from ..scorecard import compute_scorecard, assert_gate, ScorecardError
    sc = compute_scorecard(conn, run_id)
    try:
        assert_gate(sc)
        return "pass"
    except ScorecardError as exc:
        return f"blocked: {exc}"


def _sync_account_to_main(exp_conn, main_conn, account_id: str) -> None:
    """A3：私有库的账户表复制回主库（仅展示/审计用，幂等）。"""
    tables = ["paper_order", "paper_fill", "nav_snapshot", "account_ledger", "position_lot"]
    for tbl in tables:
        rows = exp_conn.execute(f"SELECT * FROM {tbl} WHERE account_id=?",
                                (account_id,)).fetchall()
        cols = [d[0] for d in exp_conn.execute(f"SELECT * FROM {tbl} LIMIT 0").description]
        ph = ",".join("?" * len(cols))
        for r in rows:
            main_conn.execute(
                f"INSERT OR REPLACE INTO {tbl}({','.join(cols)}) VALUES ({ph})",
                tuple(r[c] for c in cols))
    main_conn.commit()


def _playbook_day(conn, engine, loop, pb_daily, pb_agg, day):
    """收盘后：把当日聚合为日线 → 扫描 Playbook → 计划+次日开盘限价单。"""
    from decimal import Decimal as _D
    from ..playbook_bigyang import DailyBar
    from ..playbook_runner import run_day, record_fill_or_nofill, STRATEGY_ID
    for sym, hist in pb_daily.items():
        a = pb_agg.get(sym)
        if not a:
            continue
        today = DailyBar(day, _D(str(a["o"])), _D(str(a["h"])), _D(str(a["l"])),
                         _D(str(a["c"])), a["v"])
        hist.append(today)
        gate = TimeGate(conn)
        nxt = gate.next_session(day)
        next_open = None
        if nxt:
            row = conn.execute(
                "SELECT open FROM minute_bar WHERE symbol=? AND source='akshare_minute'"
                " AND bar_end_ts LIKE ? ORDER BY bar_end_ts LIMIT 1",
                (sym, f"{nxt}%")).fetchone()
            if row:
                next_open = _D(str(row["open"]))
        out = run_day(conn, engine, sym, hist, day, next_open, trader_fn=trader_fn, run_id=run_id)
        if out.get("orders") or out.get("reason"):
            print(f"  [big_yang] {sym} {day}: {out}")
        record_fill_or_nofill(conn, day, sym, engine)


def _postmarket_review(conn, day):
    """每日复盘（EOD）：只做确定性初筛并入队待深研。LLM 深研已移出回放主循环
    （P0 根治：回放永不等待 LLM；深研由 worker/前端按需触发
    nightly.run_pending_deep_research）。"""
    from ..nightly import deterministic_screen, queue_deep_research, ScreenParams
    from decimal import Decimal as _D
    cands = deterministic_screen(conn, day, ScreenParams(min_avg_amount_20d=_D("1000000")))
    n_pending = queue_deep_research(conn, day, cands)
    print(f"[复盘] {day} 初筛候选 {len(cands)}，已入队待深研 {n_pending}"
          f"（LLM 由 worker 按需触发）")
    # §14.1 P2：晚间摘要入 outbox（历史回放不真发 QQ，投递可审计 SIM-004）
    try:
        from ..notifications.outbox import enqueue
        enqueue(conn, "qq", f"📋 盘后复盘 {day}",
                f"初筛候选 {len(cands)} 只，已入队待深研 {n_pending}。"
                f"完整复盘包见网页复盘页。",
                dedup_key=f"eod-review:{day}", priority="p2")
    except Exception:
        pass


def _eod(conn, loop, day, engine, prices):
    from datetime import datetime as _dt
    try:
        loop.end_of_day(day, prices or {})
        try:   # 复盘失败不得杀死 runner（状态假 running 的教训）
            _postmarket_review(conn, day)
        except BaseException as exc:
            from ..db import audit as _a3
            _a3(conn, "postmarket_review_failed", actor="runner",
                detail={"day": day, "error": str(exc)[:200]})
            print(f"  [复盘] {day} 失败已审计：{type(exc).__name__}")
    except ArithmeticError as exc:
        audit(conn, "replay_eod_blocked", actor="minute_runner",
              detail={"session": day, "cause": str(exc)})
        raise ReplayBlocked(f"分钟回放对账失败：{day}")


if __name__ == "__main__":
    main()
