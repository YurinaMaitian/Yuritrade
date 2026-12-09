"""R3 前向交易 runner（规格 v4 §18 P7）：真实时间驱动的前向模拟。

与回放共用撮合/风控/账目内核；差异只在数据源与时间：
- bar_source() 注入：测试用脚本序列；生产用 akshare 分钟接口（东财→新浪回退，
  遵守限流，未验证源按 MD-001 降级标记）；
- now_fn() 注入：测试用脚本时钟；生产用墙钟；
- 15:00 EOD：独立对账（阻断即冻结）+ NAV 快照 + Playbook 日扫 + 成绩单；
- 09:15 盘前：读取 collect_live 攒的 visible 文档队列做事件分析（可选 LLM）。

真实交易仍为零——所有订单只在模拟账户内撮合（SEC-001 不变）。
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable, Optional

from .broker.engine import Bar, BrokerEngine
from .config import AssistantConfig
from .db import audit, utcnow
from .pipeline import ForwardLoop
from .timegate import TimeGate


@dataclass
class ForwardState:
    current_day: Optional[str] = None
    running: bool = True
    sessions: int = 0
    blocked: bool = False
    playbook_signals: int = 0


def _next_day_of(gate, day: str):
    """v125：下一交易日日期串 YYYY-MM-DD；取不到返回 None（valid_until 退回当日）。"""
    try:
        nxt = gate.next_session(day)
    except Exception:
        return None
    if not nxt:
        return None
    return str(nxt[0] if isinstance(nxt, (tuple, list)) else nxt)[:10]


class ForwardRunner:
    def __init__(self, conn: sqlite3.Connection, cfg: AssistantConfig,
                 engine: BrokerEngine, loop: ForwardLoop,
                 analyzer: Optional[object] = None,
                 playbook: str = ""):
        self.conn = conn
        self.cfg = cfg
        self.engine = engine
        self.loop = loop
        self.analyzer = analyzer
        self.playbook = playbook
        self.state = ForwardState()
        self.gate = TimeGate(conn)

        self._day_bars: dict[str, list] = {}   # v53 opening：当日各标的已完成 bar 累积
    # -- 主循环 -------------------------------------------------------------

    def step(self, now_iso: str, bars: dict[str, Bar]) -> None:
        """单步：bar 撮合 + EOD 检测。now_iso 为虚拟或墙钟 ISO。"""
        st = self.state
        day = now_iso[:10]
        if st.current_day is None:
            st.current_day = day
        if day != st.current_day:
            self._eod(st.current_day)
            st.current_day = day
            self._day_bars = {}
        for sym, b in bars.items():
            self.engine.on_bar(b, day)
        if bars:
            # v72 生产级修复：note_prices 此前只在定义里、从无调用点——
            # prices 缓存恒空 → _eod 的 big_yang 与 v61 策略族 for sym in prices
            # 全空转（63 天日线在库无人消费、自 v36 起零成交的根因）。
            self.note_prices(bars)
        if getattr(self, "_strategy_engines", None):
            for se in self._strategy_engines.values():
                for sym, b in bars.items():
                    se.on_bar(b, day)
        # v138b：盘中支撑失效退出接线——每 bar 对策略账户持仓查锚（入场计划失效价，
        # 缺失退回成本价），跌破即 intraday_break_check 出仓（T+1 可卖约束在函数内）
        if getattr(self, "_strategy_engines", None):
            from .strategy_exit_monitor import _lots, intraday_break_check
            from decimal import Decimal as _D
            for _sid, _se in self._strategy_engines.items():
                for _lot in _lots(_se):
                    try:
                        _anchor = None
                        try:
                            _row = self.conn.execute(
                                "SELECT ep.invalidation_price_raw FROM paper_order o"
                                " JOIN entry_plan ep ON ep.signal_id=o.signal_id"
                                " WHERE o.account_id=? AND o.symbol=? AND o.side='buy'"
                                " ORDER BY o.created_at DESC LIMIT 1",
                                (_sid, _lot.symbol)).fetchone()
                            if _row and _row[0]:
                                _anchor = _D(str(_row[0]))
                        except sqlite3.Error:
                            _anchor = None
                        if _anchor is None and getattr(_lot, "cost_price", None):
                            _anchor = _D(str(_lot.cost_price))
                        if _anchor is None:
                            continue
                        _dbars = [
                            (getattr(b, "source_ts", b[0] if isinstance(b, tuple) else ""),
                             getattr(b, "low", b[1] if isinstance(b, tuple) else None),
                             getattr(b, "is_final", True))
                            for b in self._day_bars.get(_lot.symbol, [])
                        ]
                        intraday_break_check(
                            _se, _lot.symbol, _anchor, _D("0.5"),
                            _dbars, now_iso, conn=self.conn)
                    except Exception as exc:
                        audit(self.conn, "intraday_break_failed", actor="forward",
                              detail={"strategy": _sid, "symbol": _lot.symbol,
                                      "error": str(exc)[:160]})
        # v79 盘中特征：同 bar 驱动 VOLUME_ANOMALY 唤醒（确定性；样本不足记 warming 攒历史）
        from . import market_features as _mf
        from . import morning_spike as _msp   # v138：早盘急拉影子（不下单）
        for sym, b in bars.items():
            try:
                _mf.watcher_tick(self.conn, sym, b.source_ts)
                _msp.check(self.conn, sym, b.source_ts)   # v138 正位（此前误插 except 内）
            except Exception as exc:
                audit(self.conn, "watcher_tick_failed", actor="forward",
                      detail={"symbol": sym, "error": str(exc)[:160]})
        # v100：event 入场守卫——盘中跌破失效价即撤买单（确定性，不等审议）
        from . import event_react as _er
        for sym, b in bars.items():
            try:
                _er.intraday_guard(self.conn, self.engine, sym, b.low)
            except Exception as exc:
                audit(self.conn, "event_guard_failed", actor="forward",
                      detail={"symbol": sym, "error": str(exc)[:160]})
        # v61.1：opening 改为默认常开（v53 挂 --playbook opening 与 big_yang 互斥是
        # 设计错误；评估成本可忽略——每标每日 09:45 后仅一次，且不干扰 playbook 语义）
        if self.playbook in ("", "opening") and bars:
            from . import playbook_opening_runner as _opr
            for sym, b in bars.items():
                self._day_bars.setdefault(sym, []).append(b)
                _opr.run_intraday(self.conn, self.engine, sym, day, now_iso,
                                  self._day_bars[sym])
        if now_iso[11:16] >= "15:00" and now_iso[:16] != getattr(self, "_last_eod", ""):
            self._eod(day)
            self._last_eod = now_iso[:16]

    def _strategy_inputs(self, sym: str, day: str):
        """v61 胶水层输入适配：原始日线行 + 当日聚合行（run_daily_strategies
        的 pb_daily/pb_agg 契约，同构 playbook_runner._playbook_day）。"""
        rows = self.conn.execute(
            "SELECT substr(bar_end_ts,1,10), open, high, low, close, volume"
            " FROM minute_bar WHERE symbol=? AND source='akshare_daily'"
            " AND substr(bar_end_ts,1,10) <= ? ORDER BY bar_end_ts",
            (sym, day)).fetchall()
        if not rows:
            return None, None
        today = [r for r in rows if r[0] == day]
        if today:
            agg = (day, today[0][1], max(r[2] for r in today),
                   min(r[3] for r in today), today[-1][4],
                   sum(r[5] for r in today))
        else:
            agg = None
        return rows, agg

    def _eod(self, day: str) -> None:
        st = self.state
        prices = self._last_prices()
        try:
            self.loop.end_of_day(day, prices)
            st.sessions += 1
        except ArithmeticError as exc:
            st.blocked = True
            audit(self.conn, "forward_eod_blocked", actor="forward",
                  detail={"day": day, "cause": str(exc)})
            raise
        if self.playbook == "big_yang":
            from .playbook_runner import run_day, record_fill_or_nofill, STRATEGY_ID
            from .playbook_bigyang import DailyBar
            for sym in prices:
                hist = self._daily_hist(sym, day)
                if len(hist) < 21:
                    continue
                nxt = self.gate.next_session(day)
                next_open = None
                if nxt:
                    row = self.conn.execute(
                        "SELECT open FROM minute_bar WHERE symbol=? AND source='akshare_daily'"
                        " AND bar_end_ts LIKE ? ORDER BY bar_end_ts LIMIT 1",
                        (sym, f"{nxt}%")).fetchone()
                    next_open = Decimal(str(row["open"])) if row else None
                out = run_day(self.conn, self.engine, sym, hist, day, next_open)
                st.playbook_signals += out.get("signals", 0)
                record_fill_or_nofill(self.conn, day, sym, self.engine)
        # v61 策略族接线（§8.4 独立账户分账；与 playbook 无关、常驻 EOD）：
        # 趋势突破 + 回撤企稳批处理 + 收盘版支撑失效退出（§8.6.5 close_break）。
        # next_open 传 Decimal("1") 占位——zone_limit_price 会把 ref 钳进区间，
        # 效果 = 限价挂在区间下沿；None（无下一交易日）则只出信号不下单。
        from .strategy_runner import ensure_strategy_engines, run_daily_strategies
        from .strategy_exit_monitor import eod_close_break_check
        s_engines = ensure_strategy_engines(self.conn)
        self._strategy_engines = s_engines
        pb_daily: dict = {}
        pb_agg: dict = {}
        for sym in prices:
            rows, agg = self._strategy_inputs(sym, day)
            if rows:
                pb_daily[sym] = rows
                if agg:
                    pb_agg[sym] = agg
        has_next = self.gate.next_session(day) is not None
        run_daily_strategies(self.conn, s_engines, pb_daily, pb_agg, day,
                             Decimal("1") if has_next else None, "live",
                             next_day=_next_day_of(self.gate, day))
        # v125 缺陷⑤：策略族订单 EOD 对账（no_fill 落库+清理，防僵尸单）
        try:
            from . import playbook_runner as _pr
            for _sid, _eng in s_engines.items():
                for _sym in pb_daily:
                    _pr.record_fill_or_nofill(self.conn, day, _sym, _eng)
        except Exception as _e:
            audit(self.conn, "strategy_eod_reconcile_failed", actor="forward",
                  detail={"error": str(_e)[:160]})
        eod_close_break_check(self.conn, s_engines, pb_daily, day,
                              Decimal("1") if has_next else None)
        from .scorecard import compute_scorecard, assert_gate, ScorecardError
        sc = compute_scorecard(self.conn, "forward")
        try:
            assert_gate(sc)
        except ScorecardError as exc:
            st.blocked = True
            audit(self.conn, "forward_scorecard_blocked", actor="forward",
                  detail={"day": day, "cause": str(exc)})

        if self.playbook == "opening":
            from . import playbook_opening_runner as _opr
            for sym in self._day_bars:
                _opr.eod(self.conn, self.engine, sym, day)

    # -- 数据 ---------------------------------------------------------------

    _prices_cache: dict = {}

    def _last_prices(self) -> dict[str, Decimal]:
        return dict(self._prices_cache)

    def note_prices(self, bars: dict[str, Bar]) -> None:
        for sym, b in bars.items():
            self._prices_cache[sym] = b.close

    def premarket_analysis(self, day: str, now_iso: str,
                           analyzer, collector=None) -> int:
        """盘前事件队列：处理 visible_at <= now 且未分析过的文档。
        供 collect_live 周末/隔夜攒的料在开盘前完成分析与信号。
        返回新信号数。"""
        if getattr(self, "_premarket_done", None) == day:
            return 0
        if now_iso[11:16] < "09:15":
            return 0
        from .replay_analysis import analyze_document
        rows = self.conn.execute(
            "SELECT * FROM official_document WHERE visible_at <= ?"
            " AND doc_id NOT IN (SELECT doc_id FROM document_event)",
            (now_iso,)).fetchall()
        n = 0
        for r in rows:
            sid = analyze_document(self.conn, dict(r), analyzer, self.cfg)
            if sid:
                sig = self.conn.execute(
                    "SELECT symbol, direction FROM signal WHERE signal_id=?",
                    (sid,)).fetchone()
                if sig and int(sig["direction"]) > 0:
                    ref = self._prices_cache.get(sig["symbol"])
                    if ref is not None:
                        self.loop.on_signal(sid, day, ref,
                                            decision_ts=now_iso)
                        n += 1
        self._premarket_done = day
        audit(self.conn, "forward_premarket", actor="forward",
              detail={"day": day, "docs": len(rows), "signals": n})
        return n

    def _daily_hist(self, symbol: str, day: str):
        from .playbook_bigyang import DailyBar
        rows = self.conn.execute(
            "SELECT * FROM minute_bar WHERE symbol=? AND source='akshare_daily'"
            " AND bar_end_ts < ? ORDER BY bar_end_ts",
            (symbol, f"{day}T00:00:00+08:00")).fetchall()
        hist = [DailyBar(r["bar_end_ts"][:10], Decimal(r["open"]), Decimal(r["high"]),
                         Decimal(r["low"]), Decimal(r["close"]), int(r["volume"]))
                for r in rows]
        # 当日聚合（forward 模式：当日分钟 bar 已在库——由调用方先落库再 step）
        today = self.conn.execute(
            "SELECT * FROM minute_bar WHERE symbol=? AND source='akshare_forward'"
            " AND bar_end_ts LIKE ? ORDER BY bar_end_ts",
            (symbol, f"{day}%")).fetchall()
        if today:
            o = Decimal(today[0]["open"]); c = Decimal(today[-1]["close"])
            h = max(Decimal(r["high"]) for r in today)
            l = min(Decimal(r["low"]) for r in today)
            v = sum(int(r["volume"]) for r in today)
            hist.append(DailyBar(day, o, h, l, c, v))
        return hist


def real_bar_source(symbols: list[str],
                    minute_fetcher=None,
                    db_conn: Optional[sqlite3.Connection] = None) -> Callable[[], dict[str, Bar]]:
    """生产数据源：取最新 1 分钟 bar（东财→新浪回退，遵守限流），
    新 bar 落 minute_bar(source='akshare_forward') 后返回 {symbol: Bar}。
    minute_fetcher 注入用于测试；生产用 akshare。"""

    def _fetch(symbol6: str):
        import akshare as ak
        try:
            df = ak.stock_zh_a_hist_min_em(symbol=symbol6, period="1",
                                           start_date="2099-01-01 00:00",
                                           end_date="2099-01-01 00:00", adjust="")
        except Exception:
            prefix = "sh" if symbol6[0] in ("6", "5") else "sz"
            _fn = getattr(ak, "stock_zh_a_hist_min_sina", None) or getattr(ak, "stock_zh_a_minute")
            try:
                df = _fn(symbol=prefix + symbol6, period="1", adjust="")
            except TypeError:
                df = _fn(symbol=prefix + symbol6, period="1")
        return df

    fetcher = minute_fetcher or _fetch

    _cache: dict[str, tuple] = {}   # v89：12s TTL——分钟 bar 本就 1min 级，3s 重拉全量历史是纯浪费带宽

    def source() -> dict[str, Bar]:
        out: dict[str, Bar] = {}
        for s6 in symbols:
            sym = s6 + (".SH" if s6[0] in ("6", "5") else ".SZ")
            try:
                ent = _cache.get(s6)
                if ent and time.time() - ent[0] < 12:
                    df = ent[1]
                else:
                    df = fetcher(s6)
                    _cache[s6] = (time.time(), df)
                if df is None or len(df) == 0:
                    continue
                cols = {c.lower(): c for c in df.columns}
                tcol = cols.get("时间") or cols.get("time") or cols.get("day")
                n_new = 0
                latest = None
                for _, row in df.iterrows():
                    ts = str(row[tcol]).replace(" ", "T").replace("/", "-")
                    if "+" not in ts:
                        ts += "+08:00"
                    b = Bar(symbol=sym, source_ts=ts,
                            open=Decimal(str(row[cols.get("open") or cols.get("开盘")])),
                            high=Decimal(str(row[cols.get("high") or cols.get("最高")])),
                            low=Decimal(str(row[cols.get("low") or cols.get("最低")])),
                            close=Decimal(str(row[cols.get("close") or cols.get("收盘")])),
                            volume=int(row[cols.get("volume") or cols.get("成交量")]))
                    if db_conn is not None:
                        cur = db_conn.execute(
                            "INSERT OR IGNORE INTO minute_bar(symbol, source, bar_end_ts,"
                            " open, high, low, close, volume, price_caliber, is_final)"
                            " VALUES (?,?,?,?,?,?,?,?, 'raw', 1)",
                            (sym, "akshare_forward", ts, str(b.open), str(b.high),
                             str(b.low), str(b.close), b.volume))
                        if cur.rowcount:
                            n_new += 1
                    latest = b
                # v58 修复（2026-12-07 锁案根因）：INSERT OR IGNORE 即使全重复也会
                # 隐式 BEGIN 写事务；n_new==0 时跳过 commit 会让事务挂到下一个新 bar
                # （安静期=无限期），钉死 WAL 检查点、全局 database is locked。
                # 此处必须无条件提交。
                if db_conn is not None:
                    db_conn.commit()
                if latest is not None:
                    out[sym] = latest
            except Exception as exc:
                if db_conn is not None:
                    audit(db_conn, "forward_bar_failed", actor="forward",
                          detail={"symbol": s6, "error": str(exc)[:200]})
        return out
    return source
