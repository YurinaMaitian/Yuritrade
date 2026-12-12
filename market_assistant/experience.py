"""经验假设库（v111：模块自 hypotheses 更名为 experience——
旧 hypotheses 为投顾政策密度模块（同名冲突修复）；表 folk_hypothesis/folk_forecast 独立。
原 docstring v107，2026-12-08）：folk_hypothesis + forecast + Brier 校准。

吸收链路：用户在"问 Trader"框输入经验性陈述（我认为/我觉得/朋友说的…）→
LLM 结构化 {claim, confidence, resolve_by} → 登记 forecast（关联/新建 hypothesis）→
到期 resolve（实际 yes/no）→ brier=(conf-actual)^2 入分。
纪律：登记≠采信——Brier 分才是 folk wisdom 的入场券（执行手册 B/D 节）；
来源（用户/复盘/系统）留痕，幻觉声明进 unknowns 不进假设。
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from decimal import Decimal
from typing import Optional

from .db import audit

EXPERIENCE_PAT = ("我认为", "我觉得", "我听说", "朋友说", "同事说", "经验", "我感觉",
                  "据说", "传闻", "小道消息", "照经验")


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS folk_hypothesis(
        hypothesis_id TEXT PRIMARY KEY, title TEXT, statement TEXT,
        source TEXT DEFAULT 'user', status TEXT DEFAULT 'proposed',
        created_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS folk_forecast(
        forecast_id TEXT PRIMARY KEY, hypothesis_id TEXT, claim TEXT,
        confidence TEXT, as_of TEXT, resolve_by TEXT,
        outcome TEXT, brier TEXT, created_at TEXT, resolved_at TEXT)""")
    conn.commit()


def is_experience(text: str) -> bool:
    return any(p in (text or "") for p in EXPERIENCE_PAT)


STRUCT_SCHEMA = {
    "type": "object",
    "properties": {
        "hypothesis_title": {"type": "string"},
        "claim": {"type": "string"},
        "confidence": {"type": "number"},
        "resolve_by": {"type": "string"},
    },
    "required": ["hypothesis_title", "claim", "confidence", "resolve_by"],
}


def absorb(conn: sqlite3.Connection, analyzer, text: str, as_of: str = "") -> Optional[dict]:
    """经验陈述 → 假设+预测登记。返回登记摘要或 None（LLM 失败）。"""
    ensure_tables(conn)
    prompt = (
        "把这条经验陈述结构化为 JSON：hypothesis_title(≤20字假设名)/claim(可证伪断言)/"
        "confidence(0-1 说话者的把握)/resolve_by(最晚验证日期 YYYY-MM-DD，给可验证期限)。"
        "陈述：" + text[:300])
    try:
        result = analyzer.analyze("experience_absorb", prompt, STRUCT_SCHEMA)
    except Exception as exc:
        audit(conn, "absorb_failed", actor="hypotheses", detail={"error": str(exc)[:160]})
        return None
    if not getattr(result, "ok", False):
        return None
    out = result.structured or {}
    try:
        conf = Decimal(str(min(1.0, max(0.0, float(out.get("confidence", 0.5))))))
    except Exception:
        conf = Decimal("0.5")
    now = __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc).isoformat()
    hid = "h_" + uuid.uuid4().hex[:10]
    conn.execute("INSERT INTO folk_hypothesis(hypothesis_id, title, statement, source, created_at)"
                 " VALUES(?,?,?,?,?)",
                 (hid, str(out.get("hypothesis_title") or "未命名")[:40], text[:300], "user", now))
    fid = "f_" + uuid.uuid4().hex[:10]
    conn.execute("INSERT INTO folk_forecast(forecast_id, hypothesis_id, claim, confidence, as_of,"
                 " resolve_by, created_at) VALUES(?,?,?,?,?,?,?)",
                 (fid, hid, str(out.get("claim") or "")[:300], str(conf),
                  as_of or now, str(out.get("resolve_by") or "")[:10], now))
    conn.commit()
    audit(conn, "experience_absorbed", actor="hypotheses",
          detail={"hypothesis_id": hid, "forecast_id": fid, "conf": str(conf),
                  "resolve_by": out.get("resolve_by")})
    return {"hypothesis_id": hid, "forecast_id": fid, "claim": out.get("claim"),
            "confidence": str(conf), "resolve_by": out.get("resolve_by")}


def resolve(conn: sqlite3.Connection, forecast_id: str, outcome: str) -> Optional[str]:
    """到期判定：outcome=yes/no → brier=(conf-actual)^2。"""
    ensure_tables(conn)
    r = conn.execute("SELECT confidence FROM folk_forecast WHERE forecast_id=?",
                     (forecast_id,)).fetchone()
    if not r or r["confidence"] is None:
        return None
    actual = Decimal(1 if outcome == "yes" else 0)
    brier = (Decimal(str(r["confidence"])) - actual) ** 2
    now = __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc).isoformat()
    conn.execute("UPDATE folk_forecast SET outcome=?, brier=?, resolved_at=? WHERE forecast_id=?",
                 (outcome, str(brier.quantize(Decimal("0.0001"))), now, forecast_id))
    conn.commit()
    audit(conn, "forecast_resolved", actor="hypotheses",
          detail={"forecast_id": forecast_id, "outcome": outcome, "brier": str(brier)})
    return str(brier.quantize(Decimal("0.0001")))
