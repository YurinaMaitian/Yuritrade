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

import os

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
    "properties": {"summary": {"type": "string"}, "watch": {"type": "string"}},
    "required": ["summary"],
}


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
        hh, mm = int(slot[11:13]), int(slot[14:16])
        if (hh * 60 + mm) % self.review_interval != 0 or slot == self._last_review_slot:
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
                    self._review_prompt(sym, slot, delta), REVIEW_SCHEMA)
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

    # ---------- LLM 简报 ----------
    def maybe_brief(self, now_iso: str, channel: str = "qq:ops") -> Optional[str]:
        if not self.brief_enabled:
            return None
        slot = self._cst(now_iso)
        hh, mm = int(slot[11:13]), int(slot[14:16])
        is_intraday = ((hh == 9 and mm >= 30) or (10 <= hh <= 14) or (hh == 15 and mm == 0)) \
            and slot[14:16] in self.brief_minutes
        if not (is_intraday or (hh, mm) == (21, 0)) or slot == self._last_brief_slot:
            return None
        self._last_brief_slot = slot
        audit(self.conn, "brief_attempt", actor="live_review", detail={"slot": slot})
        from .notifications.outbox import enqueue
        items = self.conn.execute(
            "SELECT route_id, title FROM discovery_item"
            " WHERE adapter_id IN ('l2_flash','dailyhot')"
            " ORDER BY retrieved_at DESC LIMIT 12").fetchall()
        lines = "\n".join(f"- [{r['route_id']}] {r['title'][:60]}" for r in items) or "- 无"
        funnel = self.conn.execute(
            "SELECT stage, SUM(count) s FROM strategy_funnel_daily WHERE day=?"
            " GROUP BY stage", (slot[:10],)).fetchall()
        ftxt = " ".join(f"{r['stage']}={r['s']}" for r in funnel) or "无"
        prompt = ("你是盘中简报员。把以下材料写成 150 字内简报（发生了什么+关注什么），"
                  "另给一句 watch：\n发现层（近 30 分钟）：\n" + lines +
                  f"\n当日策略漏斗：{ftxt}\n"
                  "输出 JSON：{\"summary\":\"...\",\"watch\":\"...\"}")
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
            body = f"{str(out.get('summary', '')).strip()}\n关注：{str(out.get('watch', '')).strip()}"
            nid = enqueue(self.conn, channel, f"简报 {slot[11:16]}", body,
                          dedup_key=f"brief:{slot}", priority="p2")
        except Exception as exc:
            audit(self.conn, "brief_error", actor="live_review",
                  detail={"slot": slot, "error": str(exc)[:160]})
            return None
        audit(self.conn, "brief_generated", actor="live_review",
              detail={"slot": slot, "notif_id": nid})
        return nid
