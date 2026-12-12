"""LLM 结构化分析 + 预算护栏 + 快推顺序（规格 10.2 / 17）。"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Optional

from ..db import utcnow
from ..notifications import outbox as ma_outbox


@dataclass
class LlmResult:
    ok: bool
    structured: Optional[dict[str, Any]]
    cost_cny: Decimal
    model_env: str
    error: str = ""


class BudgetExceeded(Exception):
    """日预算超限：调用方必须降级 rules_only_and_alert。"""


def _hash(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class Analyzer:
    """便宜模型结构化分析。call_llm 注入以便测试；生产用受控客户端。

    纪律：结构化输出必填（schema 校验），失败重试一次；仍失败记
    llm_analysis_run(ok=0) 并返回 ok=False；预算按日累计，超限抛
    BudgetExceeded，由 pipeline 降级为"规则+告警"，快推不受影响。
    """

    def __init__(self, conn: sqlite3.Connection,
                 call_llm: Optional[Callable[[str, str, int], tuple[dict, Decimal]]] = None,
                 daily_budget_cny: Decimal = Decimal("20"), model_env: str = "CHEAP_MODEL",
                 max_output_tokens: Optional[int] = None,
                 model_mode: str = "structured_extraction_only",
                 store_snapshot: bool = True):
        self.conn = conn
        self.call_llm = call_llm or self._unconfigured
        self.daily_budget = daily_budget_cny
        self.model_env = model_env
        # v127：默认读 env（v62 的覆盖只落在 forward_live 一处构造，手动/回放等
        # 路径全吃 1200 默认——19:43 深研 length 截断实案；None 才回退 1200）
        self.max_output_tokens = (max_output_tokens
                                  if max_output_tokens is not None
                                  else int(os.environ.get("MA_LLM_MAX_OUTPUT_TOKENS", "1200")))
        self.model_mode = model_mode            # llm_decision 必须显著标注污染风险
        self.store_snapshot = store_snapshot    # v2 DOC-005：input_hash 不足单独成立

    @staticmethod
    def _unconfigured(_model_env: str, _prompt: str, _max_tokens: int):
        raise RuntimeError("LLM 客户端未配置：注入 call_llm 或设置环境变量")

    def _daily_spend(self) -> Decimal:
        day = utcnow()[:10]
        row = self.conn.execute(
            "SELECT COALESCE(SUM(CAST(cost_cny AS REAL)), 0) AS s FROM llm_analysis_run"
            " WHERE created_at LIKE ?", (f"{day}%",)).fetchone()
        return Decimal(str(row["s"]))

    def _store_snapshot(self, run_id: str, purpose: str, prompt: str, schema: dict) -> None:
        """DOC-005：不可变上下文快照（事实包/输入原文/模式标签）。

        只存 input_hash 不再满足审计要求；快照内容按 as_of 时点固化，
        之后不得更新（append-only）。
        """
        payload = {
            "purpose": purpose,
            "input_text": prompt,
            "schema": schema,
            "model_env": self.model_env,      # 环境变量名，非具体模型名
            "model_mode": self.model_mode,
        }
        content_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        content_hash = hashlib.sha256(content_json.encode("utf-8")).hexdigest()
        self.conn.execute(
            "INSERT INTO model_context_snapshot(snapshot_id, run_id, provider_env,"
            " model_mode, context_kind, as_of, content_json, content_hash, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), run_id, self.model_env, self.model_mode,
             "fact_pack", utcnow()[:10], content_json, content_hash, utcnow()))
        self.conn.commit()


    def analyze(self, purpose: str, prompt: str, schema: dict) -> LlmResult:
        if self._daily_spend() >= self.daily_budget:
            raise BudgetExceeded(f"日预算 {self.daily_budget} CNY 已用尽")
        run_id = str(uuid.uuid4())
        if self.store_snapshot:
            self._store_snapshot(run_id, purpose, prompt, schema)
        input_hash = _hash(prompt)
        cost = Decimal("0")
        output: Optional[dict] = None
        ok = False
        error = ""
        retry_note = ("\n\n（上一次回答被截断或格式错误。本次只输出 JSON 对象本身，"
                      "一行完成，总字数不超过 200 字，不要任何其他文字。）")
        for attempt in range(2):                 # 结构化失败重试一次（带更强提醒）
            try:
                p = prompt if attempt == 0 else prompt + retry_note
                output, cost = self.call_llm(self.model_env, p, self.max_output_tokens)
                self._validate(output, schema)
                ok = True
                break
            except BaseException as exc:
                error = f"{type(exc).__name__}: {str(exc)[:200]}"
                output = None
        self.conn.execute(
            "INSERT INTO llm_analysis_run(run_id, model_env, purpose, input_hash, output_json,"
            " cost_cny, ok, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (run_id, self.model_env, purpose, input_hash,
             json.dumps(output, ensure_ascii=False) if output else None,
             str(cost), 1 if ok else 0, utcnow()))
        # v38：token 用量尽力落库（call 挂了 last_usage 才有；没有不阻塞）
        try:
            _u = getattr(self.call_llm, "last_usage", None)
            if _u:
                ti = (_u.get("prompt_tokens") or _u.get("input_tokens")
                      or _u.get("tokens_in"))
                to = (_u.get("completion_tokens") or _u.get("output_tokens")
                      or _u.get("tokens_out"))
                if ti or to:
                    self.conn.execute(
                        "UPDATE llm_analysis_run SET tokens_in=?, tokens_out=?"
                        " WHERE run_id=?", (ti, to, run_id))
        except Exception:
            pass
        self.conn.commit()
        return LlmResult(ok=ok, structured=output, cost_cny=cost,
                         model_env=self.model_env, error=error)

    @staticmethod
    def _validate(output: Any, schema: dict) -> None:
        if not isinstance(output, dict):
            raise ValueError("结构化输出必须是对象")
        for key in schema.get("required", []):
            if key not in output:
                raise ValueError(f"缺少必填字段: {key}")


EVENT_SCHEMA = {
    "required": ["event_type", "importance", "title"],
    "properties": {
        "event_type": {"enum": ["policy", "earnings", "rumor", "other"]},
        "importance": {"enum": ["high", "normal", "low"]},
        "symbol": {"type": ["string", "null"]},
        "summary": {"type": "string"},
    },
}


def fast_push_raw(conn: sqlite3.Connection, doc_title: str, doc_url: str,
                  source_id: str) -> Optional[str]:
    """P0/P1 级快推：原文先到 outbox（web 通道），LLM 分析后置。"""
    return ma_outbox.enqueue(
        conn, channel="web",
        title=f"[{source_id}] {doc_title}",
        body=f"原文链接: {doc_url}",
        dedup_key=f"raw:{source_id}:{doc_url}",
        priority="p1")


def rules_only_and_alert(conn: sqlite3.Connection, reason: str) -> None:
    """预算降级：不调用模型，发告警，其余链路不受影响。"""
    ma_outbox.enqueue(conn, channel="web", title="LLM 预算超限，已降级规则模式",
                      body=reason, dedup_key=f"budget-alert:{utcnow()[:10]}",
                      priority="p0")
