"""回放 LLM 分析：文档 → 结构化事件 → 可溯源信号（R1 --analyze 路径）。

- PDF 正文用 pypdf 抽取（仓库已有依赖），失败降级为标题分析并标注 degraded；
- 结构化输出必填（EVENT_DIRECTION_SCHEMA）；方向 -1/0/+1，乘 direction_multiplier；
- 每条信号挂 doc_id（无证据不生成）；模型自报置信度存为"未校准"。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from decimal import Decimal
from typing import Optional

from src.market_assistant.config import AssistantConfig
from src.market_assistant.db import utcnow
from src.market_assistant.llm.analyzer import Analyzer
from src.market_assistant import signals as ma_signals

EVENT_DIRECTION_SCHEMA = {
    "required": ["event_type", "importance", "direction", "summary", "reasoning"],
    "properties": {
        "event_type": {"enum": ["policy", "earnings", "rumor", "company_event", "other"]},
        "importance": {"enum": ["high", "normal", "low"]},
        "direction": {"enum": [-1, 0, 1]},
        "confidence": {"type": "number"},     # 模型自报，未校准
        "symbol": {"type": ["string", "null"]},
        "summary": {"type": "string"},
        # §5.4 关注分因子（可选；无法判断时必须为 null，不得猜 0 或 1）
        "materiality": {"type": ["number", "null"]},   # 重大性 ∈ [0,1]
        "relevance": {"type": ["number", "null"]},     # 与研究宇宙/持仓相关性 ∈ [0,1]
        "novelty": {"type": ["number", "null"]},       # 新颖度 ∈ [0,1]
        "materiality_reason": {"type": ["string", "null"]},
        "relevance_reason": {"type": ["string", "null"]},
        "novelty_reason": {"type": ["string", "null"]},
    },
}

PIPELINE_VERSION = "v5-p0"   # v5 ISO-002：管线版本变 → 重新处理


_HALF_LIFE = {"rumor": 60, "company_event": 240, "policy": 4320, "earnings": 7200, "other": 240}


def extract_pdf_text(content: bytes, max_chars: int = 6000) -> tuple[str, bool]:
    """返回 (正文, 是否完整)。失败/截断都返回可用文本 + degraded 标记。"""
    try:
        from pypdf import PdfReader
        import io
        reader = PdfReader(io.BytesIO(content))
        parts = []
        for page in reader.pages:
            parts.append(page.extract_text() or "")
        text = "\n".join(parts).strip()
        if not text:
            return "", False
        truncated = len(text) > max_chars
        return text[:max_chars], not truncated
    except Exception:
        return "", False


def build_prompt(title: str, text: str, degraded: bool,
                 market_ctx: Optional[dict] = None,
                 reasoning_cap: int = 100, total_cap: int = 400) -> str:
    body = text if text else title
    note = "\n【注意】PDF 正文抽取不完整，以下分析基于可得文本，标注 degraded。" if degraded else ""
    ctx_note = ""
    if market_ctx:
        ctx_note = ("\n【市场位置（当时已完成日线计算）】"
                    + "\n".join(f"{k}={v}" for k, v in market_ctx.items()
                                if v is not None and k != "day")
                    + "\n请结合该位置判断事件冲击：高位利好与低位利好的含义不同。")
    if reasoning_cap > 100:
        discipline = (
            "你是 A 股事件分析器。模型处于思维链模式：请先充分推理（思维过程独立、"
            "不占输出限额），再输出严格 JSON。\n"
            f"纪律：JSON 之外不要任何文字；reasoning 字段 ≤{reasoning_cap} 字，"
            "必须同时给出支持证据与反对证据/风险；summary ≤80 字。\n")
    else:
        discipline = (
            "你是 A 股事件分析器。基于以下官方公告内容，输出严格 JSON。\n"
            "纪律：JSON 之外不要任何文字；把分析过程写进 JSON 的 reasoning 字段"
            f"（≤{reasoning_cap} 字，说清证据与推断链条）；summary ≤60 字；"
            f"总输出 ≤{total_cap} 字。\n"
            "示例：{\"event_type\":\"company_event\",\"importance\":\"high\","
            "\"direction\":1,\"confidence\":0.7,\"symbol\":\"600176.SH\","
            "\"summary\":\"回购利好\",\"reasoning\":\"回购金额占总股本0.1%，"
            "传递低估信号，但规模小\"}\n")
    return (
        discipline
        + "{\"event_type\": policy|earnings|rumor|company_event|other,"
        " \"importance\": high|normal|low, \"direction\": -1|0|1,"
        " \"confidence\": 0~1, \"symbol\": \"600176.SH\" 或 null,"
        " \"summary\": \"一句话\"}\n"
        "规则：方向只表达事件对股价的倾向（+1 正面/-1 负面/0 中性）；"
        "官方更正/风险/处罚类不得给正方向；证据不足时 direction=0。"
        "另输出关注分因子：materiality/relevance/novelty 各为 0~1 小数，"
        "并各给一句理由（materiality_reason/relevance_reason/novelty_reason）；"
        "确实无法判断时填 null，禁止猜 0 或 1（缺失因子会使关注分不可计算）。"
        f"{note}{ctx_note}\n\n标题：{title}\n\n内容：\n{body}"
    )


def analyze_document(conn: sqlite3.Connection, doc: dict, analyzer: Analyzer,
                     cfg: AssistantConfig, allow_reanalysis: bool = False,
                     run_id: Optional[str] = None) -> Optional[str]:
    """分析单篇文档 → document_event + signal。返回 signal_id 或 None（中性/失败）。"""
    # v5 ISO-001/002/003：处理键 = run_id + 文档内容版本(sha256) + pipeline_version，
    # 跨 run 隔离——run A 的分析不得使 run B 跳过（exp5 ev5=0/sig5=0 的根因）。
    # 原始文档身份全局共享，处理状态必须 run-scoped；强制新区间不是隔离修复。
    _run_key = run_id or ""
    _dv = conn.execute("SELECT sha256 FROM official_document WHERE doc_id = ?",
                       (doc["doc_id"],)).fetchone()
    _doc_version = _dv["sha256"] if _dv else doc["doc_id"]
    # 去重比的是事件行内快照的 document_version（处理当时的版本），
    # 不得重 JOIN 当前文档——否则原文更正后 sha 变化会被"追溯"匹配，
    # 内容版本变化将永远无法触发重处理。
    existing = conn.execute(
        "SELECT event_id FROM document_event WHERE doc_id = ? AND title = ?"
        " AND (run_id IS ? OR (run_id IS NULL AND ? = ''))"
        " AND document_version IS ? AND pipeline_version = ?",
        (doc["doc_id"], doc["title"], _run_key, _run_key,
         _doc_version, PIPELINE_VERSION)).fetchone()
    if existing is not None and not allow_reanalysis:
        return None   # 同一 run 同一文档版本同一管线版本只处理一次
    from .config import reasoning_caps
    text, complete = extract_pdf_text(_read_content(doc))
    degraded = not complete
    rcap, tcap = reasoning_caps(cfg)
    prompt = build_prompt(doc["title"], text, degraded, doc.get("market_ctx"),
                          reasoning_cap=rcap, total_cap=tcap)
    result = analyzer.analyze("event_direction", prompt, EVENT_DIRECTION_SCHEMA)
    if not result.ok or not result.structured:
        return None
    out = result.structured
    direction = int(out.get("direction", 0))
    event_type = out.get("event_type", "other")
    event_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO document_event(event_id, doc_id, symbol, event_type, importance,"
        " half_life_minutes, title, published_at, created_at, run_id)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (event_id, doc["doc_id"], out.get("symbol"), event_type,
         out.get("importance", "normal"), _HALF_LIFE.get(event_type, 240),
         doc["title"], doc["published_at"], utcnow(), run_id))
    conn.execute("UPDATE document_event SET pipeline_version = ?,"
                 " document_version = ? WHERE event_id = ?",
                 (PIPELINE_VERSION, _doc_version, event_id))
    conn.commit()
    # §5.4 关注分：中性事件也打分（signed=0 仍可因风险/持仓相关性排序）。
    # 打分失败不得杀死分析主路径——审计后降级继续。
    try:
        from .attention import score_event
        score_event(conn, event_id, utcnow(),
                    cfg.attention.trust_weights(), direction,
                    factors_from_llm={
                        "materiality": out.get("materiality"),
                        "relevance": out.get("relevance"),
                        "novelty": out.get("novelty"),
                        "materiality_reason": out.get("materiality_reason"),
                        "relevance_reason": out.get("relevance_reason"),
                        "novelty_reason": out.get("novelty_reason"),
                    })
    except Exception as exc:
        from .db import audit as _audit
        _audit(conn, "attention_scoring_failed", actor="analyzer",
               detail={"event_id": event_id, "error": str(exc)[:200]})
    if direction == 0:
        return None
    confidence = Decimal(str(out.get("confidence", 0.5)))
    # 优先保留模型自己的分析过程（reasoning 字段），summary 退化为兜底
    core = (out.get("reasoning") or out.get("summary") or "")
    reasoning = core + (" [degraded]" if degraded else "") + "（未校准）"
    sid = ma_signals.create_signal(
        conn, event_id=event_id, doc_id=doc["doc_id"],
        symbol=out.get("symbol") or doc.get("symbol") or "",
        raw_direction=direction, confidence=confidence,
        reasoning=reasoning, model_env=result.model_env,
        direction_multiplier=Decimal(str(cfg.policy.direction_multiplier)))
    if run_id:
        conn.execute("UPDATE signal SET run_id=? WHERE signal_id=?", (run_id, sid))
        conn.commit()
    return sid


def _read_content(doc: dict) -> bytes:
    path = doc.get("path")
    if path:
        try:
            from pathlib import Path
            return Path(path).read_bytes()
        except Exception:
            pass
    return b""
