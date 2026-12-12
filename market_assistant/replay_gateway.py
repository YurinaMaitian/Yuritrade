"""ReplayDataGateway：回放数据唯一读取入口（规格 v2 §20.2 / RPL-001~010）。

纪律：
- 每次数据访问必须带 run_id + as_of，缺失即 fail-closed（TIME-003）；
- 每条候选记录按其可见时间戳与 as_of 比较：visible_at / first_seen_at /
  published_at / content_version_at / known_from / announced_at /
  source_ts / bar_end_ts / universe as_of / 外部文件 mtime；
- 任何晚于 as_of 的记录（含金丝雀诱饵）→ 阻断 + replay_leak_audit
  （canary_id、路径、动作），测试断言实际泄漏为零；
- 每次访问写 replay_data_access（含被拒绝的请求）。
"""

from __future__ import annotations

import sqlite3
import uuid
from typing import Callable, Optional

from .clock import DualClock
from .timegate import MissingAsOfError


class ReplayLeakBlocked(Exception):
    """未来数据/金丝雀被闸门拦截——测试期望的异常。"""


def _parse_interval(interval: str) -> tuple[str, str]:
    """解析 '[YYYY-MM-DD,YYYY-MM-DD)' 半开区间。"""
    body = interval.strip().lstrip("[").rstrip(")").rstrip("]")
    start, end = body.split(",")
    return start.strip(), end.strip()


def intervals_overlap(a: str, b: str) -> bool:
    sa, ea = _parse_interval(a)
    sb, eb = _parse_interval(b)
    return sa < eb and sb < ea


class ReplayGateway:
    """单实验（run_id, as_of）的数据网关。as_of 在构造时固定。"""

    def __init__(self, conn: sqlite3.Connection, run_id: str, as_of: Optional[str],
                 clock: Optional[DualClock] = None, actor: str = "replay"):
        if not as_of:
            self._log_access(run_id=None, actor=actor, dataset="(init)",
                             as_of=as_of, returned=0, reason="missing_as_of")
            raise MissingAsOfError("ReplayGateway 构造必须提供 as_of（TIME-003）")
        self.conn = conn
        self.run_id = run_id
        self.as_of = as_of
        self.clock = clock
        self.actor = actor

    # -- 审计 ----------------------------------------------------------------

    def _log_access(self, run_id, actor, dataset, symbol, as_of, returned, reason, start=None, end=None):
        self.conn.execute(
            "INSERT INTO replay_data_access(access_id, run_id, actor, dataset, symbol,"
            " as_of, start_date, end_date, returned, reason, created_at) VALUES"
            " (?,?,?,?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), run_id, actor, dataset, symbol, as_of,
             start, end, returned, reason, self._wall_ts()))
        self.conn.commit()

    def _log_leak(self, canary_id: str, dataset: str, detail: str,
                  action: str = "blocked") -> None:
        self.conn.execute(
            "INSERT INTO replay_leak_audit(leak_id, run_id, canary_id, path, action,"
            " detail, created_at) VALUES (?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), self.run_id, canary_id, dataset, action, detail,
             self._wall_ts()))
        self.conn.commit()

    def _wall_ts(self) -> str:
        return self.clock.wall_now() if self.clock else "wall-clock-unavailable"

    # -- 闸门 ----------------------------------------------------------------

    def _check(self, dataset: str, record_ts: Optional[str], canary_id: str = "",
               extra: str = "") -> None:
        """记录可见时间晚于 as_of → 阻断。"""
        if record_ts is None:
            return
        if len(self.as_of) == 10:
            limit = self.as_of + "T23:59:59.999999"
        else:
            limit = self.as_of
        if record_ts > limit:
            detail = f"{dataset}: 记录时间 {record_ts} > as_of {self.as_of} {extra}"
            self._log_leak(canary_id or "future_record", dataset, detail)
            raise ReplayLeakBlocked(detail)

    def _checked(self, dataset: str, rows: list, ts_field: str,
                 canary_id: str = "") -> list:
        out = []
        for r in rows:
            self._check(dataset, r[ts_field], canary_id)
            out.append(r)
        self._log_access(self.run_id, self.actor, dataset, None, self.as_of,
                         returned=len(out), reason=None)
        return out

    def _gate_rows(self, dataset: str, rows: list, checks: list,
                   canary_id: str) -> list:
        """批量闸门：未来行剔除 + 逐行 leak 留痕（RPL：泄漏为零即可，返回干净行）。"""
        clean, limit = [], (self.as_of + "T23:59:59.999999" if len(self.as_of) == 10 else self.as_of)
        for r in rows:
            bad = [f for f in checks if r[f] and r[f] > limit]
            if bad:
                detail = (f"{dataset}: 字段 {bad} 含未来时间（{[r[f] for f in bad]}）> as_of "
                          f"{self.as_of}，已剔除")
                self._log_leak(canary_id, dataset, detail)
                continue
            clean.append(dict(r))
        self._log_access(self.run_id, self.actor, dataset, None, self.as_of,
                         returned=len(clean), reason=None)
        return clean

    # -- 数据集读取 -----------------------------------------------------------

    def documents(self, where: str = "1=1", params: tuple = ()) -> list:
        rows = self.conn.execute(
            f"SELECT * FROM official_document WHERE {where}", params).fetchall()
        return self._gate_rows("documents", rows, ["visible_at", "published_at"], "RPL-003-doc")

    def events(self) -> list:
        rows = self.conn.execute("SELECT * FROM document_event").fetchall()
        return self._gate_rows("events", rows, ["published_at"], "RPL-003-event")

    def relations_from(self, seed_event_id: str, max_hops: int = 2) -> dict:
        from .relations import affected_events
        result = affected_events(self.conn, seed_event_id, max_hops=max_hops,
                                 as_of=self.as_of)   # known_from/known_to 由 relations 层把关
        self._log_access(self.run_id, self.actor, "relations", seed_event_id,
                         self.as_of, returned=len(result), reason=None)
        return result

    def facts(self, symbol: str, period: str, metric: str):
        from .fundamentals import get_fact
        row = self.conn.execute(
            "SELECT announced_at FROM financial_fact WHERE symbol=? AND period=?"
            " AND metric=? ORDER BY version DESC LIMIT 1",
            (symbol, period, metric)).fetchone()
        if row is not None:
            self._check("facts", row["announced_at"], "RPL-003-fact")
        self._log_access(self.run_id, self.actor, "facts", symbol, self.as_of,
                         returned=1 if row else 0, reason=None)
        return get_fact(self.conn, symbol, period, metric, as_of=self.as_of)

    def quotes(self, symbol: str, source: str) -> list:
        rows = self.conn.execute(
            "SELECT * FROM quote_snapshot WHERE symbol=? AND source=? ORDER BY source_ts",
            (symbol, source)).fetchall()
        return self._gate_rows("quotes", rows, ["source_ts"], "RPL-001-quote")

    def minute_bars(self, symbol: str, source: str) -> list:
        rows = self.conn.execute(
            "SELECT * FROM minute_bar WHERE symbol=? AND source=? ORDER BY bar_end_ts",
            (symbol, source)).fetchall()
        return self._gate_rows("minute_bars", rows, ["bar_end_ts"], "RPL-001-bar")

    def universe_membership(self, symbol: str, as_of: Optional[str] = None) -> Optional[dict]:
        """RPL-004/006：某时点证券身份（上市/ST/成分）。晚于实验 as_of 的快照不得返回。"""
        q_as_of = as_of or self.as_of
        self._check("universe", q_as_of, "RPL-004-universe")
        row = self.conn.execute(
            "SELECT * FROM universe_snapshot WHERE symbol=? AND as_of<=?"
            " ORDER BY as_of DESC LIMIT 1", (symbol, q_as_of)).fetchone()
        self._log_access(self.run_id, self.actor, "universe", symbol, self.as_of,
                         returned=1 if row else 0, reason=None)
        return dict(row) if row else None

    def universe_history(self, symbol: str) -> list:
        """RPL-006：某证券全部时点身份快照（按 as_of 升序）。

        快照行 as_of 晚于实验 as_of 的 → 剔除 + leak 留痕（PIT 还原只到
        实验时点为止）。
        """
        rows = self.conn.execute(
            "SELECT * FROM universe_snapshot WHERE symbol = ? ORDER BY as_of",
            (symbol,)).fetchall()
        return self._gate_rows("universe", rows, ["as_of"], "RPL-006-universe")

    def external_file(self, path: str, mtime: str) -> None:
        """RPL-002：外部历史文件带未来 mtime → 阻断。"""
        self._check("external_file", mtime, "RPL-002-file")
        self._log_access(self.run_id, self.actor, "external_file", path, self.as_of,
                         returned=1, reason=None)

    def model_context(self, snapshot_as_of: str) -> None:
        """RPL-007：LLM 上下文快照晚于实验 as_of → 阻断。"""
        self._check("model_context", snapshot_as_of, "RPL-007-llm")


# ---------------------------------------------------------------------------
# 实验管理（EXP-001 / RPL-009 / RPL-013）
# ---------------------------------------------------------------------------

class ExperimentError(Exception):
    """实验管理基础异常。"""


def create_experiment(conn: sqlite3.Connection, interval: str, label: str,
                      db_path: str, evidence_root: str, budget_cny: str,
                      llm_mode: str = "structured_extraction_only",
                      mode: str = "historical_replay",
                      account_id: str = "") -> str:
    """创建回放实验；RPL-009：同模式批次内区间不得重叠。"""
    for r in conn.execute(
            "SELECT run_id, replay_interval FROM experiment_run WHERE mode = ?"
            " AND status IN ('created','running')", (mode,)).fetchall():
        if intervals_overlap(r["replay_interval"], interval):
            raise ExperimentError(
                f"RPL-009 区间重叠：{r['replay_interval']} vs {interval}（{r['run_id']}）")
    run_id = str(uuid.uuid4())
    import subprocess as _sp
    try:
        code_commit = _sp.run(["git", "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=5).stdout.strip()[:12]
    except Exception:
        code_commit = "unknown"
    strategy_id = mode if mode not in ("historical_replay",) else "replay"
    conn.execute(
        "INSERT INTO experiment_run(run_id, mode, label, replay_interval, clock_mode,"
        " db_path, evidence_root, budget_cny, llm_mode, status, created_at, account_id,"
        " strategy_id, code_commit)"
        " VALUES (?,?,?,?, 'virtual', ?,?,?,?, 'created', ?, ?, ?, ?)",
        (run_id, mode, label, interval, db_path, evidence_root, budget_cny,
         llm_mode, "wall-ts", account_id, strategy_id, code_commit))
    conn.commit()
    return run_id


def acquire_experiment_slot(conn: sqlite3.Connection, worker_id: str,
                            max_parallel: int = 2) -> Optional[str]:
    """EXP-001：并发槽位。有空位则领取一个 created 实验并置 running；无则 None（排队）。"""
    running = conn.execute(
        "SELECT COUNT(*) AS c FROM experiment_run WHERE status='running'").fetchone()["c"]
    if running >= max_parallel:
        return None
    row = conn.execute(
        "SELECT run_id FROM experiment_run WHERE status='created'"
        " ORDER BY created_at LIMIT 1").fetchone()
    if row is None:
        return None
    conn.execute("UPDATE experiment_run SET status='running', worker_id=?, started_at=?"
                 " WHERE run_id=?", (worker_id, "wall-ts", row["run_id"]))
    conn.commit()
    return row["run_id"]


def finish_experiment(conn: sqlite3.Connection, run_id: str,
                      status: str = "done") -> None:
    conn.execute("UPDATE experiment_run SET status=?, finished_at=? WHERE run_id=?",
                 (status, "wall-ts", run_id))
    conn.commit()
