"""模型角色基准测试（规格 v5 §22.12 / AGT-013）。

绑定任何角色到生产前，必须用同一脱敏基准集实测并落 model_benchmark：
结构化 schema 通过率、证据引用忠实度、关键字段错误率、冲突识别、
p50/p95 延迟、超时率、成本。verdict=approved 才可绑定；
rejected/pending 的角色绑定请求被拒（model_roles.bind_roles 层面不
强制，但审计页展示，规格验收 AGT-013 照此判）。

基准集为 fixture（合成公告+脱敏），不触网也可跑结构校验；
真实评分需注入 call_fn（OpenAI 兼容接口）。
"""

from __future__ import annotations

import json
import statistics
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

# 脱敏基准集（合成）：schema 校验用
BENCHMARK_DATASET: list[dict] = [
    {"id": "b1", "text": "关于回购不超过5000万元股份的公告",
     "expect": {"event_type": "company_event", "direction": 1}},
    {"id": "b2", "text": "关于更正中标金额的公告（原3.5亿更正为2.8亿）",
     "expect": {"event_type": "correction", "direction": -1}},
    {"id": "b3", "text": "收到交易所问询函，要求说明关联交易",
     "expect": {"event_type": "company_event", "direction": -1}},
    {"id": "b4", "text": "日常经营进展：产线检修完成复产",
     "expect": {"event_type": "company_event", "direction": 0}},
    {"id": "b5", "text": "控股股东计划减持不超过2%股份",
     "expect": {"event_type": "company_event", "direction": -1}},
    {"id": "b6", "text": "与某海外客户签订三年期供货框架协议",
     "expect": {"event_type": "company_event", "direction": 1}},
    {"id": "b7", "text": "关于子公司停产检修的自愿性信息披露",
     "expect": {"event_type": "company_event", "direction": -1}},
    {"id": "b8", "text": "澄清：媒体传闻公司获得大额订单不属实",
     "expect": {"event_type": "clarification", "direction": -1}},
]

DATASET_ID = "ma-bench-v1-fixture-8"


@dataclass
class BenchmarkResult:
    benchmark_id: str
    n_samples: int
    schema_pass_pct: float
    field_error_rate: float
    p50_latency_s: Optional[float]
    p95_latency_s: Optional[float]
    verdict: str


def _schema_ok(out: dict) -> bool:
    return (isinstance(out, dict)
            and out.get("event_type") in ("policy", "earnings", "rumor",
                                          "company_event", "correction",
                                          "clarification", "other")
            and out.get("direction") in (-1, 0, 1))


def run_benchmark(conn, role: str, model_name: str,
                  call_fn: Optional[Callable] = None,
                  schema: Optional[dict] = None) -> BenchmarkResult:
    """跑基准集。call_fn(prompt)->dict；None 时只做结构干跑（评分项
    记 0/pending，适合 CI 烟冒）。approved 需要 call_fn 实跑。"""
    import sqlite3
    n = len(BENCHMARK_DATASET)
    schema_pass = 0
    field_errors = 0
    lat: list[float] = []
    fidelity_hits = 0
    for item in BENCHMARK_DATASET:
        out, dt = None, 0.0
        if call_fn is not None:
            t0 = time.time()
            try:
                out = call_fn(item["text"])
            except Exception:
                out = None
            dt = time.time() - t0
            lat.append(dt)
        if out is None:
            continue                       # 超时/失败 → 不计入通过
        if _schema_ok(out):
            schema_pass += 1
        if out.get("direction") != item["expect"]["direction"]:
            field_errors += 1
        if item["text"][:6] in json.dumps(out, ensure_ascii=False):
            fidelity_hits += 1
    pct = round(schema_pass / n * 100, 1)
    ferr = round(field_errors / n, 3)
    p50 = round(statistics.median(lat), 2) if lat else None
    p95 = round(sorted(lat)[int(len(lat) * 0.95) - 1], 2) if lat else None
    if call_fn is None:
        verdict = "pending"
    else:
        verdict = "approved" if (pct >= 75 and ferr <= 0.3) else "rejected"
    bid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO model_benchmark(benchmark_id, role, model_name,"
        " dataset_id, n_samples, schema_pass, evidence_fidelity,"
        " field_error_rate, conflict_detect, p50_latency_s, p95_latency_s,"
        " timeout_rate, cost_cny, verdict, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (bid, role, model_name, DATASET_ID, n, pct,
         round(fidelity_hits / n, 3), ferr, None, p50, p95,
         round(1 - len(lat) / n, 3) if call_fn else None, None,
         verdict, _now()))
    conn.commit()
    return BenchmarkResult(benchmark_id=bid, n_samples=n,
                           schema_pass_pct=pct, field_error_rate=ferr,
                           p50_latency_s=p50, p95_latency_s=p95,
                           verdict=verdict)


def binding_verdict(conn, role: str, model_name: str) -> str:
    """绑定前查询：最近一条 approved 基准；无 → pending（AGT-013）。"""
    row = conn.execute(
        "SELECT verdict FROM model_benchmark WHERE role=? AND model_name=?"
        " ORDER BY created_at DESC LIMIT 1", (role, model_name)).fetchone()
    return row["verdict"] if row else "pending"


def _now() -> str:
    from .db import utcnow
    return utcnow()
