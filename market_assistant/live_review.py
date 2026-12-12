"""盘中定期审议 + LLM 简报（v60）。

把回放侧已验证的 5 分钟审议 / NO_CHANGE 范式接到实时前向：
- maybe_review：整 5 分钟槽触发、每槽一次；无实质变化 → MarketWatcher
  NO_CHANGE 留痕不打扰；有变化 → 对活动标的调 cheap trader（APPROVE/VETO），
  VETO 撤该标的活跃订单。Analyzer 自带日预算熔断（BudgetExceeded → 降级审计）。
- maybe_brief：盘中 :00/:30 及 21:00 复盘版；发现层近 30 分钟 + 当日策略漏斗
  → cheap worker 摘要 → outbox（运维群路由）+ notification（工作台简报面板可见）。

挂载：forward_live 主循环（持有 engine/analyzer），每轮调用一次即可，
槽位与幂等由本模块自理。
"""
from __future__ import annotations
import json

import os
import sqlite3

from typing import Optional

from .db import audit
from .market_watch import MarketWatcher, WakeEvent

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["APPROVE", "VETO"]},
        "reason": {"type": "string"},
    },
    "required": ["action", "reason"],
}

BRIEF_SCHEMA = {
    "type": "object",
    "properties": {
        "overall": {"type": "string"},
        "themes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "theme": {"type": "string"},
                    "what": {"type": "string"},
                    "why": {"type": "string"},
                    "watch": {"type": "string"},
                },
                "required": ["theme", "what"],
            },
        },
    },
    "required": ["overall", "themes"],
}


def _deep_slot() -> str:
    """深研槽位开关（D7 预承诺）：night=15:10 随筛选器（默认）；preopen=8:30 盘前
    整合 digest + 9:00 深研。变更走 env+重启。"""
    return os.environ.get("MA_DEEP_RESEARCH_SLOT", "night")


class LiveReview:
    def __init__(self, conn, analyzer, engine=None):
        self.conn = conn
        self.analyzer = analyzer
        self.engine = engine
        self._last_review_slot: Optional[str] = None
        self._last_brief_slot: Optional[str] = None
        self._marks: dict = {}
        # v60 可配置开关（.env 生效，无需发版）：
        #   MA_REVIEW_INTERVAL_MINUTES  审议间隔分钟数，默认 5；"0" = 关闭审议
        #   MA_BRIEF_ENABLED            "0"/"false"/"off" 关闭简报
        #   MA_BRIEF_MINUTES            盘中简报分钟位（逗号分隔），默认 "00,30"；
        #                               21:00 复盘版不受此控、随 MA_BRIEF_ENABLED
        self.review_interval = int(os.environ.get("MA_REVIEW_INTERVAL_MINUTES", "5") or "5")
        self.brief_enabled = os.environ.get("MA_BRIEF_ENABLED", "1").lower() not in ("0", "false", "off")
        self.brief_minutes = {m.strip() for m in os.environ.get("MA_BRIEF_MINUTES", "00,30").split(",") if m.strip()}

    @staticmethod
    def _cst(now_iso: str) -> str:
        """v63.2：forward 的 now 是 UTC（审计 slot 实锤 05:50Z）——简报时段窗口
        （10<=hh<=14）在 UTC 下永不成立导致简报静默空转；统一转 +08:00 再判时段。"""
        from datetime import datetime, timezone, timedelta
        dt = datetime.fromisoformat(str(now_iso).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%dT%H:%M")

    # ---------- 5 分钟定期审议 ----------
    def maybe_review(self, now_iso: str, interval: int = 5) -> str:
        if self.review_interval <= 0:
            return "disabled"
        slot = self._cst(now_iso)
        # v236：休市日不推简报（周六/周日闸门；精确到节假日的交易所日历另立项）
        from datetime import datetime as _dt
        if _dt.strptime(slot[:10], "%Y-%m-%d").weekday() >= 5:
            return None
        hh, mm = int(slot[11:13]), int(slot[14:16])
        # v77 夜间降频：交易时段（09:15-15:00）按配置间隔；盘外自动放宽到
        # MA_REVIEW_NIGHT_INTERVAL（默认 30 分钟）——盘后心跳太密观感吵
        trading = "09:15" <= slot[11:16] <= "15:30"   # v83：含 15:05 EOD 处理窗口
        eff = self.review_interval if trading else max(
            self.review_interval, int(os.environ.get("MA_REVIEW_NIGHT_INTERVAL", "30")))
        if (hh * 60 + mm) % eff != 0 or slot == self._last_review_slot:
            return "skip"
        self._last_review_slot = slot
        marks = self._watermarks()
        prev = self._marks
        self._marks = marks
        delta = {k: marks[k] - prev.get(k, 0) for k in marks}
        watcher = MarketWatcher(self.conn, run_id="live")
        if not any(delta.values()):
            watcher.emit(WakeEvent("ALL", "watcher", "NO_CHANGE", f"{slot}+08:00",
                                   f"ALL|watcher|PERIODIC_REVIEW|{slot}", {"slot": slot}))
            return "no_change"
        decided = 0
        for sym in self._active_symbols():
            try:
                result = self.analyzer.analyze(
                    "trader_periodic_review",
                    self._append_context(self._review_prompt(sym, slot, delta), slot),
                    REVIEW_SCHEMA)
            except Exception as exc:   # 预算熔断/网络/超时 → 降级不阻塞主循环
                audit(self.conn, "trader_review_failed", actor="live_review",
                      detail={"symbol": sym, "slot": slot, "error": str(exc)[:160]})
                continue
            if getattr(result, "ok", False):
                decided += 1
                out = result.structured or {}
                if out.get("action") == "VETO":
                    self._veto_symbol(sym, slot, str(out.get("reason", "")))
            else:   # v63：ok=False（API 报错响应）此前静默吞掉——必须留痕
                audit(self.conn, "trader_review_not_ok", actor="live_review",
                      detail={"symbol": sym, "slot": slot,
                              "error": str(getattr(result, "error", "") or result.structured)[:160]})
        audit(self.conn, "periodic_review", actor="live_review",
              detail={"slot": slot, "delta": delta, "decided": decided})
        return f"reviewed:{decided}"

    def _veto_symbol(self, sym, slot, reason):
        n = 0
        if self.engine is not None:
            for o in list(self.engine.account.orders.values()):
                if o.symbol == sym and o.status in ("open", "partially_filled"):
                    self.engine.cancel(o.order_id)
                    n += 1
        audit(self.conn, "trader_veto", actor="live_review",
              detail={"symbol": sym, "slot": slot, "cancelled": n, "reason": reason[:160]})

    def _active_symbols(self):
        if self.engine is None:
            return []
        return sorted({o.symbol for o in self.engine.account.orders.values()
                       if o.status in ("open", "partially_filled")})

    def _watermarks(self):
        c = self.conn
        cnt = lambda sql: c.execute(sql).fetchone()[0]
        return {
            "docs": cnt("SELECT COUNT(*) FROM official_document"),
            "events": cnt("SELECT COUNT(*) FROM document_event"),
            "discovery": cnt("SELECT COUNT(*) FROM discovery_item"),
            "orders": cnt("SELECT COUNT(*) FROM paper_order"),
            "fills": cnt("SELECT COUNT(*) FROM paper_fill"),
        }

    def _append_context(self, prompt: str, slot: str) -> str:
        """v83 inbox：把"最新简报 + 未消费唤醒卡"注入审议 prompt——
        消费指针落审计（cards_injected 记 card_ids），重启不丢、同卡不重复喂。"""
        extra = []
        try:
            b = self.conn.execute(
                "SELECT title, body FROM notification WHERE title LIKE '简报%'"
                " ORDER BY created_at DESC LIMIT 1").fetchone()
            if b:
                # v162：行对象可能是 tuple（无 row_factory）——字符串下标抛 TypeError 才会
                # 撞到 except sqlite3.Error（彼时 NameError 的触发源）；双形态兼容取值
                if isinstance(b, sqlite3.Row):
                    _t, _body = b["title"], b["body"]
                else:
                    _t, _body = b[0], b[1]
                extra.append(f"最近简报《{_t}》要点：{_body[:200]}")
        except sqlite3.Error:
            pass
        try:
            from . import event_cards as _ec
            _ec.ensure_table(self.conn)
            rows = self.conn.execute(
                "SELECT e.card_id, e.theme, e.what, e.why, e.actionability FROM event_card e"
                " WHERE e.wake_status != 'archive'"
                " AND NOT EXISTS (SELECT 1 FROM audit_log a WHERE a.action='cards_injected'"
                "   AND a.detail_json LIKE '%' || e.card_id || '%')"
                " ORDER BY e.created_at DESC LIMIT 3").fetchall()
            if rows:
                ids = []
                lines = []
                for r in rows:
                    seg = f"- [{r['actionability']}] {r['theme']}：{str(r['what'])[:80]}"
                    if r["why"]:
                        seg += f"（影响：{str(r['why'])[:60]}）"
                    lines.append(seg)
                    ids.append(r["card_id"])
                extra.append("需关注的解读卡（确定性规则已判定，供审议）：\n" + "\n".join(lines))
                audit(self.conn, "cards_injected", actor="live_review",
                      detail={"slot": slot, "card_ids": ids})
        except sqlite3.Error:
            pass
        return prompt + ("\n" + "\n".join(extra) if extra else "")

    def _review_prompt(self, sym, slot, delta):
        rows = []
        if self.engine is not None:
            for o in self.engine.account.orders.values():
                if o.symbol == sym:
                    rows.append(f"- {o.side} {o.quantity} @ {o.limit_price} ({o.status})")
        for f in self.conn.execute(
                "SELECT side, quantity, price FROM paper_fill"
                " WHERE symbol=? ORDER BY rowid DESC LIMIT 5", (sym,)).fetchall():
            rows.append(f"- fill {f['side']} {f['quantity']} @ {f['price']}")
        return (f"你是盘中审议员。标的 {sym}，时点 {slot}。\n"
                f"自上次审议新增：公告{delta['docs']} 事件{delta['events']} "
                f"发现{delta['discovery']} 订单{delta['orders']} 成交{delta['fills']}。\n"
                f"当前活动订单/近期成交：\n" + ("\n".join(rows) or "- 无") +
                "\n仅输出 JSON：{\"action\":\"APPROVE\"或\"VETO\",\"reason\":\"一句话\"}。"
                "证据不足或常规波动 → APPROVE；出现证伪持仓逻辑的信号 → VETO。")

    def maybe_review_package(self, now_iso: str) -> Optional[str]:
        """v80：每日复盘包——15:05 槽（收盘数据全落库后）生成一次/日。"""
        slot = self._cst(now_iso)
        day = slot[:10]
        if slot[11:16] < "15:05" or getattr(self, "_last_pkg_day", None) == day:  # v193：同上窗口化
            return None
        self._last_pkg_day = day
        from . import reviews_daily
        return reviews_daily.build_review_package(self.conn, self.analyzer, day=day)

    def maybe_triage(self, now_iso: str) -> dict:
        """v97 影子分诊：每槽给近期未 LLM 分诊的条目补 triage_llm（预算
        MA_TRIAGE_LLM_PER_SLOT 默认 10），确定性版保留在 det_* 字段供 A/B 对照。"""
        if os.environ.get("MA_TRIAGE_LLM", "0") not in ("1", "true"):
            return {"skipped": "off"}
        slot = self._cst(now_iso)
        from . import triage as _triage
        _triage.ensure_columns(self.conn)
        budget = int(os.environ.get("MA_TRIAGE_LLM_PER_SLOT", "10"))
        rows = self.conn.execute(
            "SELECT discovery_id, title, adapter_id, fact_status, triage FROM discovery_item"
            " WHERE adapter_id IN ('l2_flash','dailyhot')"
            " AND (triage IS NULL OR json_extract(triage,'$.triage_version')='deterministic_v70')"
            " ORDER BY retrieved_at DESC LIMIT ?", (budget * 3,)).fetchall()
        done = failed = 0
        for r in rows:
            if done >= budget:
                break
            merged = _triage.fill_llm(self.conn, self.analyzer, dict(r))
            if merged is None:
                failed += 1
                continue
            self.conn.execute("UPDATE discovery_item SET triage=? WHERE discovery_id=?",
                              (json.dumps(merged, ensure_ascii=False), r["discovery_id"]))
            self.conn.commit()
            done += 1
        if done or failed:
            audit(self.conn, "triage_llm_sweep", actor="live_review",
                  detail={"slot": slot, "done": done, "failed": failed})
        return {"done": done, "failed": failed}

    def maybe_event_scan(self, now_iso: str) -> dict:
        """v87：事件×候选碰撞扫描——候选票出现在当日重要快讯标题即留痕唤醒。"""
        slot = self._cst(now_iso)
        from . import event_react
        try:
            return event_react.scan(self.conn, day=slot[:10], engine=self.engine)
        except Exception as exc:
            audit(self.conn, "event_scan_failed", actor="live_review",
                  detail={"slot": slot, "error": str(exc)[:160]})
            return {"hits": 0, "error": str(exc)[:100]}


    def maybe_position_guard(self, now_iso: str):
        """v136 手动持仓护栏：每标每日每档一次——成本下浮5%/10% 无条件提醒
        （无锚点持仓的防温水煮青蛙；提醒≠指令，卖出永远用户自主）。输出=Trader
        活动流水可见的 POSITION_RISK 唤醒+审计。"""
        try:
            lots = self.conn.execute(
                "SELECT symbol, cost_price FROM real_position_lot"
                " WHERE available>0 OR quantity>0").fetchall()
        except sqlite3.Error:
            return None
        day = self._cst(now_iso)[:10]
        fired = 0
        for lot in lots:
            sym = lot["symbol"]
            try:
                price = float(lot["cost_price"] or 0)
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            row = self.conn.execute(
                "SELECT close FROM minute_bar WHERE symbol=? AND is_final=1"
                " ORDER BY bar_end_ts DESC LIMIT 1", (sym,)).fetchone()
            if not row:
                continue
            try:
                last = float(row["close"])
            except (TypeError, ValueError):
                continue
            drop = (price - last) / price * 100
            for level in (10.0, 5.0):          # 降序：触最高档即止，每档每日一条
                if drop >= level:
                    key = f"guard|{sym}|{day}|{level}"
                    seen = self.conn.execute(
                        "SELECT 1 FROM audit_log WHERE action='position_guard'"
                        " AND detail_json LIKE ?", (f'%{key}%',)).fetchone()
                    if seen:
                        break
                    try:
                        from .market_watch import MarketWatcher, WakeEvent
                        MarketWatcher(self.conn, run_id="live").emit(WakeEvent(
                            sym, "guard", "POSITION_RISK", self._cst(now_iso)[:16], key,
                            {"cost": price, "last": last, "drop_pct": round(drop, 2),
                             "level": level, "note": "手动持仓成本下浮提醒（非指令）"}))
                    except Exception:
                        pass
                    audit(self.conn, "position_guard", actor="live_review",
                          detail={"symbol": sym, "cost": price, "last": last,
                                  "drop_pct": round(drop, 2), "level": level,
                                  "day": day, "key": key})
                    fired += 1
                    break   # 每档每日一条，触最高档即止
        return {"checked": len(lots), "fired": fired} if lots else None

    def maybe_issue_summaries(self, now_iso: str):
        """议题滚动摘要日刷（v117c-1）：21:00 槽批量刷新+结案检查；按日幂等。"""
        slot = self._cst(now_iso)
        if (int(slot[11:13]), int(slot[14:16])) != (21, 0):
            return None
        day = slot[:10]
        try:
            row = self.conn.execute(
                "SELECT value_json FROM system_metric WHERE name='issue_summary_refresh_date'"
            ).fetchone()
            if row and (row[0] or "") == day:
                return None
        except sqlite3.Error:
            pass
        from . import issue_tracker as _it
        out = _it.refresh_summaries(self.conn, self.analyzer)
        closed = _it.close_check(self.conn)
        out = {**out, **closed}
        self.conn.execute(
            "INSERT OR REPLACE INTO system_metric(name, at, value_json)"
            " VALUES('issue_summary_refresh_date', ?, ?)", (now_iso, day))
        self.conn.commit()
        audit(self.conn, "issue_summary_refresh", actor="live_review",
              detail={**out, "day": day})
        return out

    def _deep_analyzer(self):
        """候选深研专用分析器（v129）：独立角色 CANDIDATE_ANALYST_MODEL——深研决定
        明天研究哪 20 只，质量不值得托付免费档；cheap 继续管卡片/简报/摘要。"""
        from .llm.analyzer import Analyzer
        from .llm.client import openai_compatible_client
        return Analyzer(self.conn, call_llm=openai_compatible_client(),
                        model_env="CANDIDATE_ANALYST_MODEL")

    def maybe_rss(self, now_iso: str):
        """v152：RSS 一手源轮询（10 分钟门，幂等）。配置 RSS_FEEDS / RSSHUB_*。"""
        slot = self._cst(now_iso)
        if int(slot[14:16]) % 10 != 0:
            return None
        from . import rss_poller as _rp
        try:
            return _rp.poll(self.conn)
        except Exception as exc:
            audit(self.conn, "rss_poll_failed", actor="live_review",
                  detail={"error": str(exc)[:160]})
            return None

    def maybe_preopen(self, now_iso: str):
        """盘前架构（v122）：8:30 槽建 digest（幂等）；9:00 槽深研（仅 preopen 模式）。"""
        slot = self._cst(now_iso)
        hm = slot[11:16]
        if "08:30" <= hm < "09:00":  # v193：窗口化（build_digest 当日幂等）
            from . import premarket as _pm
            return _pm.build_digest(self.conn, self.analyzer)
        if "09:00" <= hm < "09:30" and _deep_slot() == "preopen":  # v193：窗口化（deep 幂等跳过）
            from . import nightly_screen as _ns
            return _ns.deep_research(self.conn, self._deep_analyzer())
        return None

    def maybe_position_review(self, now_iso: str):
        """v202 持仓日研：8:30 窗口 + 日守卫（v193 规则）；high → POSITION_RISK 唤醒。"""
        hm = self._cst(now_iso)[11:16]
        if not ("08:30" <= hm < "09:00"):
            return None
        day = self._cst(now_iso)[:10]
        if getattr(self, "_last_pos_review_day", None) == day:
            return None
        self._last_pos_review_day = day
        from . import position_review as _pr
        try:
            return _pr.run_daily(self.conn, self._deep_analyzer(), day)
        except Exception as exc:
            audit(self.conn, "position_review_slot_failed", actor="live_review",
                  detail={"error": str(exc)[:200]})
            self.conn.commit()
            return None

    def maybe_screen(self, now_iso: str):
        """v85：夜间筛选器——15:10 槽（EOD 批处理完成后）跑全市场初筛，写候选表。
        候选生效于下一次 forward 重启（--include-candidates 启动时并入行情池）。"""
        slot = self._cst(now_iso)
        day = slot[:10]
        if slot[11:16] < "15:10" or getattr(self, "_last_screen_day", None) == day:  # v193：>= 窗口+日一次（精确分钟 vs 夜间30分钟间隔相位抖动，12-10 缺候选实案）
            return None
        self._last_screen_day = day
        from . import nightly_screen
        res = nightly_screen.build_partitioned(self.conn, day=day)  # v130 三委员会
        if res.get("picked"):
            try:
                res["deep"] = nightly_screen.deep_research(
                    self.conn, self._deep_analyzer(), res["day"],
                    limit=int(os.environ.get("MA_SCREEN_DEEP", "20")))
                try:
                    from . import issue_tracker
                    res["issues"] = issue_tracker.auto_create(self.conn, res["day"])
                except Exception as exc:
                    audit(self.conn, "topic_watch_failed", actor="live_review",
                          detail={"error": str(exc)[:160]})
            except Exception as exc:
                audit(self.conn, "candidate_deep_sweep_failed", actor="live_review",
                      detail={"error": str(exc)[:160]})
        return res

    def maybe_cards(self, now_iso: str) -> dict:
        """v72-MVP：解读卡清扫——跟随审议槽触发（盘后政策消息同样产卡），
        每槽预算 MA_CARD_BUDGET_PER_SLOT（默认 3）条；唤醒判定全确定性。"""
        from . import event_cards
        slot = self._cst(now_iso)
        if slot == getattr(self, "_last_cards_slot", None):
            return {"cards": 0, "skipped": "dup_slot"}
        self._last_cards_slot = slot
        try:
            res = event_cards.sweep(self.conn, self.analyzer, now_iso=slot)
            from . import issue_tracker as _it
            _it.advance(self.conn)   # v117b：新卡→开放议题证据链+节点核对
        except Exception as exc:
            audit(self.conn, "event_cards_sweep_failed", actor="live_review",
                  detail={"slot": slot, "error": str(exc)[:160]})
            return {"cards": 0, "error": str(exc)[:100]}
        if res["cards"]:
            audit(self.conn, "event_cards_sweep", actor="live_review",
                  detail={"slot": slot, **res})
        return res

    # ---------- LLM 简报 ----------
    def maybe_brief(self, now_iso: str, channel: str = None) -> Optional[str]:
        # v77：渠道可配（MA_BRIEF_CHANNEL）——QQ 通道未配通时切 "web" 即 sent
        channel = channel or os.environ.get("MA_BRIEF_CHANNEL", "qq:ops")
        if not self.brief_enabled:
            return None
        slot = self._cst(now_iso)
        # v236：休市日不推简报（周六/周日闸门；精确到节假日的交易所日历另立项）
        from datetime import datetime as _dt
        if _dt.strptime(slot[:10], "%Y-%m-%d").weekday() >= 5:
            return None
        hh, mm = int(slot[11:13]), int(slot[14:16])
        is_intraday = ((hh == 9 and mm >= 30) or (10 <= hh <= 14) or (hh == 15 and mm == 0)) \
            and slot[14:16] in self.brief_minutes
        if not (is_intraday or (hh, mm) == (21, 0)) or slot == self._last_brief_slot:
            return None
        self._last_brief_slot = slot
        audit(self.conn, "brief_attempt", actor="live_review", detail={"slot": slot})
        from .notifications.outbox import enqueue
        from . import triage as _triage
        _triage.ensure_columns(self.conn)
        # v142：增量窗——只取距本槽 45 分钟内的发现（此前无时间窗：每槽都重总结
        # 早盘同一批消息，09:30→11:00 内容复读实案）
        from datetime import datetime as _dt, timedelta as _td
        _since = (_dt.fromisoformat(slot) - _td(hours=8, minutes=45)).strftime("%Y-%m-%dT%H:%M:%S")
        base = ("SELECT route_id, title, json_extract(triage,'$.importance') AS imp,"
                " json_extract(triage,'$.relevance') AS rel FROM discovery_item"
                " WHERE adapter_id IN ('l2_flash','dailyhot')"
                " AND retrieved_at >= ?"
                " AND (filter_flags IS NULL OR filter_flags NOT LIKE '%\"blocked\":1%') ")
        # v76（v71 最薄切片）：importance 优先排序（critical>high>medium>low），组内时间倒序；
        # JSON1 不可用时优雅回退纯时间序
        order = ("ORDER BY CASE json_extract(triage,'$.importance')"
                 " WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,"
                 " retrieved_at DESC LIMIT 15")
        try:
            items = self.conn.execute(base + order, (_since,)).fetchall()
        except sqlite3.OperationalError:
            items = self.conn.execute(base + "ORDER BY retrieved_at DESC LIMIT 15", (_since,)).fetchall()
        # v218 措辞纪律（§15.2/§156 待办#3）：挂单≠买入——策略挂出的限价单未成交时
        # 严禁表述为"已买入/已建仓"；成交与否以成交记录为准，简报只陈述事实
        _discipline = "措辞纪律：挂单≠买入——限价单未成交不得表述为已买入/已建仓；\n"
        # v69：原文全量进 prompt（此前截 60 字只剩标题骨架）；importance/relevance 标注随行
        def _tag(r):
            t = f"{r['imp'] or ''}"
            if r["rel"]:
                t += "·持仓相关"
            return f"[{r['route_id']}·{t}]" if t.strip("·") else f"[{r['route_id']}]"
        if not items:
            audit(self.conn, "brief_no_new_items", actor="live_review",
                  detail={"slot": slot})
            return None   # v142：窗口内无新发现——安静跳过，不复读旧闻

        # v218 双群分级：窗口内有 high/critical 或持仓相关（rel≥0.5）→ 升级必达群
        _hot = False
        for _r in items:
            try:
                if str(_r["imp"] or "") in ("critical", "high") \
                        or float(_r["rel"] or 0) >= 0.5:
                    _hot = True
                    break
            except (TypeError, ValueError):
                continue
        lines = "\n".join(f"- {_tag(r)} {r['title']}" for r in items)
        # v83：简报引用最新解读卡（前置 3 张，不重复占条目名额）
        try:
            from . import event_cards as _ec
            _ec.ensure_table(self.conn)
            for cr in self.conn.execute(
                    "SELECT theme, what FROM event_card ORDER BY created_at DESC LIMIT 3").fetchall():
                lines = f"- [已解读·{cr['theme']}] {str(cr['what'])[:100]}\n" + lines
        except sqlite3.Error:
            pass
        funnel = self.conn.execute(
            "SELECT stage, SUM(count) s FROM strategy_funnel_daily WHERE day=?"
            " GROUP BY stage", (slot[:10],)).fetchall()
        ftxt = " ".join(f"{r['stage']}={r['s']}" for r in funnel) or "无"
        prompt = (
            "你是资深市场解读员。基于以下快讯原文（时间倒序），输出结构化解读：\n"
            "1) 按主题归并（政策与宏观/板块异动/个股事件/海外与商品/其他），每个主题给：\n"
            "   - what：发生了什么——必须带具体主体与数字；严禁空泛表述"
            "（如'政治局会议召开'不合格，须写清核心表述：加力稳就业稳企业稳市场稳预期、"
            "房地产发展新模式基础制度平稳落地等实际要点）；\n"
            "   - why：为什么重要（影响链条：谁受益/谁承压，与当前市场的关系）；\n"
            "   - watch：接下来盯什么。\n"
            "2) 无实质内容的娱乐/社会条目直接忽略；主题数 ≤6；\n"
            "3) 篇幅纪律（v147 回调）：总览 ≤80 字；what ≤150 字（必须含主体+数字+"
            "传导机制，禁止空话）；why ≤120 字（影响链+受益/承压方）；watch ≤60 字"
            "（可执行盯梢点）。宁可少主题不可超字数。\n"
            "快讯原文：\n" + _discipline + lines +
            f"\n当日策略漏斗：{ftxt}\n"
            "输出 JSON：{\"overall\":\"一句话总览\",\"themes\":["
            "{\"theme\":\"...\",\"what\":\"...\",\"why\":\"...\","
            "\"watch\":\"...\"}]}")
        try:
            result = self.analyzer.analyze("brief_digest", prompt, BRIEF_SCHEMA)
        except Exception as exc:
            audit(self.conn, "brief_failed", actor="live_review",
                  detail={"slot": slot, "error": str(exc)[:160]})
            return None
        if not getattr(result, "ok", False):   # v63：静默洞补审计
            audit(self.conn, "brief_not_ok", actor="live_review",
                  detail={"slot": slot,
                          "error": str(getattr(result, "error", "") or result.structured)[:160]})
            return None
        try:
            out = result.structured or {}
            themes = out.get("themes") or []
            lines_out = [f"总览：{str(out.get('overall', '')).strip()}"]
            for th in themes[:6]:
                if not isinstance(th, dict):
                    continue
                seg = f"\n■ {str(th.get('theme', '')).strip()}：{str(th.get('what', '')).strip()}"
                if th.get("why"):
                    seg += f"（影响：{str(th['why']).strip()}）"
                if th.get("watch"):
                    seg += f" 盯：{str(th['watch']).strip()}"
                lines_out.append(seg)
            body = "\n".join(lines_out)
            _route = ("qq:strategy" if (_hot and str(channel).startswith("qq:"))
                      else channel)
            nid = enqueue(self.conn, _route, f"简报 {slot[11:16]}", body,
                          dedup_key=f"brief:{slot}", priority="p2")
        except Exception as exc:
            audit(self.conn, "brief_error", actor="live_review",
                  detail={"slot": slot, "error": str(exc)[:160]})
            return None
        audit(self.conn, "brief_generated", actor="live_review",
              detail={"slot": slot, "notif_id": nid,
                      "route": _route, "hot": _hot})
        return nid
