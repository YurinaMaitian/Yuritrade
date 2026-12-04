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
                 max_output_tokens: int = 1200):
        self.conn = conn
        self.call_llm = call_llm or self._unconfigured
        self.daily_budget = daily_budget_cny
        self.model_env = model_env
        self.max_output_tokens = max_output_tokens

    @staticmethod
    def _unconfigured(_model_env: str, _prompt: str, _max_tokens: int):
        raise RuntimeError("LLM 客户端未配置：注入 call_llm 或设置环境变量")

    def _daily_spend(self) -> Decimal:
        day = utcnow()[:10]
        row = self.conn.execute(
            "SELECT COALESCE(SUM(CAST(cost_cny AS REAL)), 0) AS s FROM llm_analysis_run"
            " WHERE created_at LIKE ?", (f"{day}%",)).fetchone()
        return Decimal(str(row["s"]))

    def analyze(self, purpose: str, prompt: str, schema: dict) -> LlmResult:
        if self._daily_spend() >= self.daily_budget:
            raise BudgetExceeded(f"日预算 {self.daily_budget} CNY 已用尽")
        input_hash = _hash(prompt)
        cost = Decimal("0")
        output: Optional[dict] = None
        ok = False
        error = ""
        for attempt in range(2):                 # 结构化失败重试一次
            try:
                output, cost = self.call_llm(self.model_env, prompt, self.max_output_tokens)
                self._validate(output, schema)
                ok = True
                break
            except Exception as exc:
                error = str(exc)
                output = None
        self.conn.execute(
            "INSERT INTO llm_analysis_run(run_id, model_env, purpose, input_hash, output_json,"
            " cost_cny, ok, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), self.model_env, purpose, input_hash,
             json.dumps(output, ensure_ascii=False) if output else None,
             str(cost), 1 if ok else 0, utcnow()))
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
