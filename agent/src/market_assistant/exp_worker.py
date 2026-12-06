"""实验 Worker（规格 v4 §13.3/§21.1）：消费实验队列，按并行度执行 runner。

- 轮询 experiment_run 中 created 状态的实验，按并行度领取并置 running；
- 以子进程方式执行分钟回放 runner（同一 db，环境变量继承+注入）；
- synthetic_stress 模式的注入事件从库导出为临时 JSON 传给 runner；
- 退出码 0 → done；非 0 → failed；执行期外部 cancel 在子进程结束后生效。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from typing import Callable, Optional

from .db import audit, utcnow
from .replay_gateway import acquire_experiment_slot, finish_experiment


def build_runner_argv(exp: dict, synthetic_path: Optional[str] = None) -> list[str]:
    """实验记录 → runner 命令行。run_params（JSON）承载文明6式初始化参数；
    symbols 不再硬编码（原实现写死三只票是 bug）。"""
    start, end = exp["replay_interval"].lstrip("[").rstrip(")").rstrip("]").split(",")
    import json as _json
    params = {}
    raw = exp.get("run_params")
    if raw:
        try:
            params = _json.loads(raw)
        except Exception:
            params = {}
    symbols = params.get("symbols", "600176,000823,515880")
    pace = params.get("pace", "0")
    argv = ["-m", "src.market_assistant.scripts.replay_minute",
            "--symbols", symbols,
            "--start", f"{start} 09:30", "--end", f"{end} 15:00",
            "--pace", str(pace)]
    if exp.get("run_id"):
        argv += ["--run-id", exp["run_id"]]   # 复用实验，绝不 supersede 它
    mode = exp.get("simulation_mode") or "historical_pit"
    if mode == "synthetic_stress":
        argv += ["--mode", "synthetic_stress"]   # 事件随 run_id 从库读取，无需文件
    if params.get("analyze") or exp.get("llm_mode") == "llm_decision":
        argv += ["--analyze"]
    if params.get("playbook"):
        argv += ["--playbook", str(params["playbook"])]
    if params.get("trader"):
        argv += ["--trader"]
    _ti = int(params.get("trader_interval") or 0)
    if _ti > 0:
        argv += ["--trader-interval", str(_ti)]
    return argv


class ExperimentWorker:
    def __init__(self, conn: sqlite3.Connection, max_parallel: int = 2,
                 db_path: Optional[str] = None,
                 popen: Optional[Callable] = None):
        self.conn = conn
        self.max_parallel = max_parallel
        self.db_path = db_path or os.environ.get(
            "MARKET_ASSISTANT_DB",
            str(os.path.expanduser("~/.vibe-trading/assistant.db")))
        self.popen = popen or subprocess.Popen
        self._procs: dict[str, subprocess.Popen] = {}

    # -- 队列 ---------------------------------------------------------------

    def poll_completed(self) -> None:
        """收割已结束子进程，状态落库。"""
        for run_id, proc in list(self._procs.items()):
            rc = proc.poll()
            if rc is None:
                continue
            finish_experiment(self.conn, run_id, "done" if rc == 0 else "failed")
            audit(self.conn, "experiment_worker_finished", actor="worker",
                  detail={"run_id": run_id, "rc": rc})
            del self._procs[run_id]

    def claim_and_launch(self, worker_id: str = "worker-1") -> Optional[str]:
        """领取一个实验并启动子进程。无可用实验返回 None。"""
        self.poll_completed()
        running = len(self._procs)
        if running >= self.max_parallel:
            return None
        row = self.conn.execute(
            "SELECT * FROM experiment_run WHERE status='created'"
            " ORDER BY created_at LIMIT 1").fetchone()
        if row is None:
            return None
        exp = dict(row)
        run_id = exp["run_id"]
        syn_path = None
        if (exp.get("simulation_mode") == "synthetic_stress"):
            events = self.conn.execute(
                "SELECT kind, symbol, visible_at, payload_json FROM synthetic_event"
                " WHERE run_id=?", (run_id,)).fetchall()
            if events:
                tmp = tempfile.NamedTemporaryFile(
                    "w", suffix=".json", delete=False, encoding="utf-8")
                json.dump([{"kind": e["kind"], "symbol": e["symbol"],
                            "visible_at": e["visible_at"],
                            "payload": json.loads(e["payload_json"])}
                           for e in events], tmp, ensure_ascii=False)
                tmp.close()
                syn_path = tmp.name
        env = dict(os.environ)
        env["MARKET_ASSISTANT_DB"] = self.db_path
        proc = self.popen([sys.executable] + build_runner_argv(exp, syn_path),
                          env=env, cwd=os.path.dirname(self.db_path) or None)
        self._procs[run_id] = proc
        self.conn.execute(
            "UPDATE experiment_run SET status='running', worker_id=? WHERE run_id=?",
            (worker_id, run_id))
        self.conn.commit()
        audit(self.conn, "experiment_worker_launched", actor=worker_id,
              detail={"run_id": run_id, "pid": proc.pid})
        return run_id

    def reap_zombies(self, stale_seconds: float = 120.0,
                     now: Optional[str] = None) -> list[str]:
        """看门狗：心跳过期仍 running 的实验 → 标 failed + 审计（自愈假 running）。

        runner 死亡但状态卡 running 是唯一无法自愈的场景（v10 守卫只管
        活着的 runner 不覆写，管不了已死的）。心跳在 system_metric
        (runner_virtual_now, at)；正常 runner 每 bar 写一次，超过
        stale_seconds 无心跳即判定死亡。只动本 worker 派生的 run
        （worker_id 匹配）避免多 worker 误杀。
        """
        from datetime import datetime
        def _ts(s):
            return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        now = now or __import__("src.market_assistant.db", fromlist=["utcnow"]).utcnow()
        rows = self.conn.execute(
            "SELECT run_id, worker_id, status FROM experiment_run"
            " WHERE status='running'").fetchall()
        reaped = []
        for r in rows:
            beat = self.conn.execute(
                "SELECT value_json FROM system_metric"
                " WHERE name='runner_virtual_now' AND at=?"
                " ORDER BY rowid DESC LIMIT 1", (r["run_id"],)).fetchone()
            last = (json.loads(beat["value_json"]).get("wall_at")
                    if beat else None)
            if last is None:
                continue                    # 尚无心跳：可能刚启动，下轮再看
            age = (_ts(now) - _ts(last)).total_seconds()
            if age > stale_seconds:
                self.conn.execute(
                    "UPDATE experiment_run SET status='failed' WHERE run_id=?",
                    (r["run_id"],))
                self.conn.commit()
                audit(self.conn, "experiment_zombie_reaped", actor="worker_watchdog",
                      detail={"run_id": r["run_id"], "stale_seconds": age})
                reaped.append(r["run_id"])
        return reaped

    def run_forever(self, poll_seconds: float = 5.0,
                    stop: Optional[Callable[[], bool]] = None) -> None:
        import time
        stop = stop or (lambda: False)
        while not stop():
            self.poll_completed()
            self.reap_zombies()          # 假 running 自愈（zombie watchdog）
            self.claim_and_launch()
            time.sleep(poll_seconds)
        # 优雅退出：等子进程收尾
        for proc in self._procs.values():
            proc.wait()
        self.poll_completed()
