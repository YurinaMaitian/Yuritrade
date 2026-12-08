"""实时采集 runner（R2 shadow：真实抓取 + 快推 + 分析，交易等开盘）。

- 按配置频率轮询 cninfo（手工关注池），尊重限流（403/429 降频不绕过）；
- 新公告 → 证据链落盘 → outbox 快推（web 通道）→ 便宜模型结构化分析；
- 盘后/非交易日：分析与提醒照跑，交易由前向 runner 在开盘后执行（TIME-004）；
- 断点续采：source_checkpoint；心跳：source_heartbeat；全部可审计。
"""

from __future__ import annotations

import sqlite3
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from .adapters import cninfo as cn
from .config import AssistantConfig
from .db import audit, utcnow
from .llm.analyzer import Analyzer, fast_push_raw
from .replay_analysis import analyze_document
from .sources.collector import Collector
from .timegate import TimeGate


@dataclass
class LiveStats:
    polls: int = 0
    new_docs: int = 0
    pushed: int = 0
    analyzed: int = 0
    errors: int = 0


def _safe_audit(conn: sqlite3.Connection, action: str, **kw) -> None:
    """v54 最后防线：采集进程绝不能因审计写库失败而退出（重启循环×99 的教训）。
    db.audit 内部已有 3 次重试 + 降级，这里再兜底一次异常路径。"""
    try:
        audit(conn, action, **kw)
    except Exception as exc:  # pragma: no cover
        print(f"[live-audit-failed] {action}: {exc}", file=sys.stderr)


class LiveCollector:
    """单个轮询循环；stop() 优雅退出。tick() 单轮可独立测试。"""

    def __init__(self, conn: sqlite3.Connection, cfg: AssistantConfig,
                 collector: Collector, analyzer: Optional[Analyzer],
                 sleep: Callable[[float], None] = time.sleep):
        self.conn = conn
        self.cfg = cfg
        self.collector = collector
        self.analyzer = analyzer
        self.sleep = sleep
        self._stop = False
        self.stats = LiveStats()
        # v89：cninfo 证券列表中不存在的标的（ETF/北交所等）静默跳过——
        # 此前每 tick 抛 RuntimeError → 每 7 秒一条降级审计刷屏（515880 实案）
        self._cninfo_skip: set[str] = set()

    def stop(self) -> None:
        self._stop = True

    def tick(self, symbol6: str, column: str, start_date: str) -> int:
        """单轮采集单个标的：返回本标的新文档数。fetcher 注入用于测试。"""
        src_id = f"cninfo_{column}"
        if symbol6 in self._cninfo_skip:
            return 0   # v89：已知不存在于 cninfo 证券列表（ETF 等），静默跳过
        try:
            anns = cn.fetch_announcements(symbol6, start_date, utcnow()[:10],
                                          column=column, fetcher=self._fetcher)
            self.stats.polls += 1
        except Exception as exc:
            self.stats.errors += 1
            if "证券列表中找不到" in str(exc):
                # v89：源端确认该标的无公告列表（ETF/北交所）——收录静默跳过集，
                # 一次性审计说明原因，此后零噪音
                self._cninfo_skip.add(symbol6)
                _safe_audit(self.conn, "cninfo_skip_symbol", actor="live",
                            detail={"symbol": symbol6, "reason": str(exc)[:120]})
            else:
                _safe_audit(self.conn, "live_poll_failed", actor="live",
                            detail={"symbol": symbol6, "error": str(exc)[:200]})
            return 0
        new = 0
        for a in anns:
            if self.collector.get_checkpoint(src_id, f"seen:{a.announcement_id}"):
                continue
            try:
                content = cn.fetch_document(a, fetcher=self._fetcher)
                doc = cn.to_raw_document(a, content)
                res = self.collector.ingest(doc)   # 证据链（写后复读/去重/落盘）
                gate = TimeGate(self.conn)
                vis = cn.visible_time(a.published_at, gate.is_session_open,
                                      gate.next_session)
                self.conn.execute("UPDATE official_document SET visible_at=? WHERE doc_id=?",
                                  (vis, res.doc_id))
                self.conn.commit()
                self.collector.set_checkpoint(src_id, f"seen:{a.announcement_id}", "1")
                if res.is_new:
                    new += 1
                    self.stats.new_docs += 1
                    # 快推（官方原文先于 LLM 解读）
                    if fast_push_raw(self.conn, a.title, a.full_url, src_id):
                        self.stats.pushed += 1
                    # 结构化分析（盘后也可跑：当晚复盘可见，交易等开盘）
                    if self.analyzer is not None:
                        row = self.conn.execute(
                            "SELECT * FROM official_document WHERE doc_id=?",
                            (res.doc_id,)).fetchone()
                        if analyze_document(self.conn, dict(row), self.analyzer, self.cfg):
                            self.stats.analyzed += 1
            except Exception as exc:
                self.stats.errors += 1
                _safe_audit(self.conn, "live_doc_failed", actor="live",
                            detail={"url": a.full_url, "error": str(exc)[:200]})
        return new

    _fetcher: Optional[Callable] = None

    def run(self, symbols: list[tuple[str, str]], start_date: str,
            interval_seconds: int = 300, fetcher=None) -> LiveStats:
        """持续轮询直到 stop()。symbols=[(code6, column), ...]。"""
        if fetcher is not None:
            self._fetcher = fetcher
        while not self._stop:
            for s6, col in symbols:
                if self._stop:
                    break
                self.tick(s6, col, start_date)
            self.sleep(interval_seconds)
        return self.stats
