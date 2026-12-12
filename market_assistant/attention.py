"""关注分（规格 v4 §5.4）：只用于排序，不是预期收益。

attention        = |direction| x materiality x relevance x source_trust x novelty x decay
signed_attention = sign(direction) x attention
decay            = 2 ^ (-事件年龄 / 该事件类型半衰期)

纪律：
- materiality / relevance / novelty 属于 [0,1]，模型无法判断时必须为 None，
  不得自动填 0 或 1；任一必要因子未知 -> 关注分标记不可计算，
  但官方原文提醒仍可发送（关注分不阻塞快推）。
- direction 属于 [-1,1]；中性事件 direction=0，signed=0，但 attention 仍可
  因风险/持仓相关性参与排序。
- 价格/成交量/板块确认存 market_confirmation，不混入本公式。
- 买入必须另过证据/情景/失效/流动性/仓位/T+1 门槛，关注分阈值不得单独触发。
- 同一事件的新转载不重复加分（转载不重复调 LLM，EV-002）；新增事实只
  作用于新 event_version。
"""

from __future__ import annotations

import json
import math
import sqlite3
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from .db import utcnow


class AttentionError(ValueError):
    """关注分输入非法（越界/未来数据）。"""


@dataclass
class AttentionFactors:
    """因子快照：值 + 理由留痕（§5.4：materiality/relevance/novelty 必须保存理由）。"""

    direction: Decimal
    materiality: Optional[Decimal] = None
    relevance: Optional[Decimal] = None
    novelty: Optional[Decimal] = None
    source_trust: Optional[Decimal] = None        # 来自来源分级配置，不是模型输出
    source_tier: Optional[int] = None
    age_minutes: Optional[Decimal] = None
    half_life_minutes: Optional[int] = None
    materiality_reason: Optional[str] = None
    relevance_reason: Optional[str] = None
    novelty_reason: Optional[str] = None


@dataclass
class AttentionScore:
    computable: bool
    attention: Optional[Decimal] = None           # 无符号
    signed_attention: Optional[Decimal] = None
    decay: Optional[Decimal] = None
    not_computable_reasons: list[str] = field(default_factory=list)
    factors: Optional[AttentionFactors] = None

    def to_json(self) -> str:
        f = self.factors
        return json.dumps({
            "computable": self.computable,
            "attention": str(self.attention) if self.attention is not None else None,
            "signed_attention": str(self.signed_attention)
                if self.signed_attention is not None else None,
            "decay": str(self.decay) if self.decay is not None else None,
            "not_computable_reasons": self.not_computable_reasons,
            "factors": {
                "direction": str(f.direction),
                "materiality": str(f.materiality) if f.materiality is not None else None,
                "relevance": str(f.relevance) if f.relevance is not None else None,
                "novelty": str(f.novelty) if f.novelty is not None else None,
                "source_trust": str(f.source_trust) if f.source_trust is not None else None,
                "source_tier": f.source_tier,
                "age_minutes": str(f.age_minutes) if f.age_minutes is not None else None,
                "half_life_minutes": f.half_life_minutes,
                "materiality_reason": f.materiality_reason,
                "relevance_reason": f.relevance_reason,
                "novelty_reason": f.novelty_reason,
            } if f else None,
        }, ensure_ascii=False)


def _check_unit(name: str, v: Optional[Decimal], lo: Decimal, hi: Decimal) -> None:
    if v is None:
        return
    if not (lo <= v <= hi):
        raise AttentionError(f"{name} 越界 [{lo},{hi}]: {v}（不得静默截断）")


def decay_factor(age_minutes: Decimal, half_life_minutes: int) -> Decimal:
    """decay = 2^(-age/half_life)。age<0 是未来数据——直接拒绝。"""
    if half_life_minutes <= 0:
        raise AttentionError(f"半衰期必须为正: {half_life_minutes}")
    if age_minutes < 0:
        raise AttentionError(f"事件年龄为负（未来数据）: {age_minutes} 分钟")
    return Decimal(str(math.exp2(-float(age_minutes) / float(half_life_minutes))))


def compute_attention(factors: AttentionFactors) -> AttentionScore:
    """按 §5.4 公式计算；必要因子缺失 -> computable=False（不填 0/1）。"""
    _check_unit("direction", factors.direction, Decimal("-1"), Decimal("1"))
    for name in ("materiality", "relevance", "novelty", "source_trust"):
        _check_unit(name, getattr(factors, name), Decimal("0"), Decimal("1"))

    missing: list[str] = []
    if factors.materiality is None:
        missing.append("materiality 未知（模型未给出，不得自动填值）")
    if factors.relevance is None:
        missing.append("relevance 未知（模型未给出，不得自动填值）")
    if factors.novelty is None:
        missing.append("novelty 未知（模型未给出，不得自动填值）")
    if factors.source_trust is None or factors.source_tier is None:
        missing.append("source_trust 未知（来源未分级）")
    if factors.age_minutes is None or factors.half_life_minutes is None:
        missing.append("事件年龄/半衰期未知，decay 不可计算")
    if missing:
        return AttentionScore(computable=False, factors=factors,
                              not_computable_reasons=missing)

    dec = decay_factor(factors.age_minutes, factors.half_life_minutes)
    attention = (abs(factors.direction) * factors.materiality * factors.relevance
                 * factors.source_trust * factors.novelty * dec)
    sign = Decimal("1") if factors.direction > 0 else (
        Decimal("-1") if factors.direction < 0 else Decimal("0"))
    return AttentionScore(computable=True, attention=attention,
                          signed_attention=sign * attention, decay=dec,
                          factors=factors)


def source_trust_for_tier(tier: Optional[int],
                          weights: dict[int, Decimal]) -> Optional[Decimal]:
    """来源分级 -> 信任权重（研究配置）；未知 tier -> None（不可计算）。"""
    if tier is None:
        return None
    return weights.get(int(tier))


def event_source_tier(conn: sqlite3.Connection, source_id: Optional[str]) -> Optional[int]:
    """document -> official_document.source_id -> data_source.tier。"""
    if not source_id:
        return None
    row = conn.execute("SELECT tier FROM data_source WHERE source_id = ?",
                       (source_id,)).fetchone()
    return int(row["tier"]) if row else None


def _d_or_none(v) -> Optional[Decimal]:
    if v is None or v == "":
        return None
    return Decimal(str(v))


def _age_minutes(visible_at: str, at_ts: str) -> float:
    from datetime import datetime
    def parse(s: str):
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    return (parse(at_ts) - parse(visible_at)).total_seconds() / 60.0


def score_event(conn: sqlite3.Connection, event_id: str, at_ts: str,
                weights: dict[int, Decimal], direction: int,
                factors_from_llm: Optional[dict] = None) -> AttentionScore:
    """对单个 event_version 计算关注分并落库（document_event 关注分字段）。

    factors_from_llm 键: materiality/relevance/novelty（值可空=未知）
    及 materiality_reason/relevance_reason/novelty_reason（理由留痕）。
    缺键即未知，不自动填 0/1。at_ts 为排序时点（回放用 virtual_now）。
    """
    ev = conn.execute("SELECT * FROM document_event WHERE event_id = ?",
                      (event_id,)).fetchone()
    if ev is None:
        raise KeyError(event_id)
    doc = conn.execute("SELECT source_id, visible_at FROM official_document"
                       " WHERE doc_id = ?", (ev["doc_id"],)).fetchone()
    llm = factors_from_llm or {}
    f = AttentionFactors(
        direction=Decimal(int(direction)),   # 由调用方传入（signal.direction 或 LLM 原始输出）
        materiality=_d_or_none(llm.get("materiality")),
        relevance=_d_or_none(llm.get("relevance")),
        novelty=_d_or_none(llm.get("novelty")),
        materiality_reason=llm.get("materiality_reason"),
        relevance_reason=llm.get("relevance_reason"),
        novelty_reason=llm.get("novelty_reason"),
        source_tier=event_source_tier(conn, doc["source_id"] if doc else None),
        half_life_minutes=int(ev["half_life_minutes"]),
    )
    f.source_trust = source_trust_for_tier(f.source_tier, weights)
    visible_at = doc["visible_at"] if doc else None
    f.age_minutes = (Decimal(str(_age_minutes(visible_at, at_ts)))
                     if visible_at else None)     # 显式未知，不猜
    score = compute_attention(f)
    conn.execute(
        "UPDATE document_event SET materiality=?, relevance=?, novelty=?,"
        " materiality_reason=?, relevance_reason=?, novelty_reason=?,"
        " attention=?, signed_attention=?, attention_computable=?,"
        " attention_factors_json=?, attention_computed_at=?"
        " WHERE event_id=?",
        (str(f.materiality) if f.materiality is not None else None,
         str(f.relevance) if f.relevance is not None else None,
         str(f.novelty) if f.novelty is not None else None,
         f.materiality_reason, f.relevance_reason, f.novelty_reason,
         str(score.attention) if score.attention is not None else None,
         str(score.signed_attention) if score.signed_attention is not None else None,
         1 if score.computable else 0, score.to_json(), utcnow(), event_id))
    conn.commit()
    return score


def rank_events(conn: sqlite3.Connection, at_ts: str, limit: int = 50,
                only_computable: bool = True) -> list[sqlite3.Row]:
    """按 signed_attention 降序（提醒/研究排序用，不是买入触发）。

    不可计算事件排后（NULLS LAST）；中性事件（signed=0）保留——
    风险/持仓相关性仍可能需要提醒（§5.4）。
    """
    q = ("SELECT event_id, symbol, title, event_type, attention, signed_attention,"
         " attention_computable FROM document_event")
    if only_computable:
        q += " WHERE attention_computable = 1"
    q += " ORDER BY signed_attention DESC NULLS LAST, attention DESC NULLS LAST LIMIT ?"
    return conn.execute(q, (limit,)).fetchall()


def record_market_confirmation(conn: sqlite3.Connection, event_id: str,
                               kind: str, payload: dict) -> str:
    """价格/成交量/板块确认独立存储（§5.4：不混入消息关注分）。"""
    cid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO market_confirmation(confirmation_id, event_id, kind, payload_json,"
        " created_at) VALUES (?,?,?,?,?)",
        (cid, event_id, kind, json.dumps(payload, ensure_ascii=False), utcnow()))
    conn.commit()
    return cid
