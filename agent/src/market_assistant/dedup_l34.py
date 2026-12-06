"""文档去重第 3-4 级（规格 v4 §5.1）。

- 第 3 级：SimHash 近似文本召回 + 词集合 Jaccard 确认（两阶段）。
  短中文文本上 SimHash 单独用对"转载尾缀"过敏感、对无关文本又不敏感，
  召回/确认分离是稳妥做法；确认阈值是研究配置。
- 第 4 级：事件聚类 = 实体 + 事件类型 + 关键数字 + 事件日期 + 时间窗口。
  关键数字用 Jaccard 重叠度；**无法确定时先保留为相关事件，不得为降低
  重复率而强行合并**（§5.1 原话）。

第 1-2 级（dedup_key / sha256 精确）在入库层已存在，本模块在其之后运行。
历史信号永久关联当时的事件版本，合并只影响新文档的归属，不回改历史。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

SIMHASH_BITS = 64
SIMHASH_RECALL_THRESHOLD = 14        # 候选召回（宽松），确认交给 Jaccard
TOKEN_JACCARD_CONFIRM_MIN = Decimal("0.6")
DEFAULT_CLUSTER_WINDOW_HOURS = 24
DEFAULT_NUMBER_JACCARD_MIN = Decimal("0.5")

_TOKEN_RE = re.compile(r"[0-9a-zA-Z一-鿿]+")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


# ---------------------------------------------------------------------------
# 第 3 级：SimHash 召回 + Jaccard 确认
# ---------------------------------------------------------------------------

def _tokens(text: str) -> list[str]:
    toks: list[str] = []
    for piece in _TOKEN_RE.findall(text):
        if re.fullmatch(r"[一-鿿]+", piece):
            toks.extend(piece[i:i + 2] for i in range(len(piece) - 1))
        else:
            toks.append(piece.lower())
    return toks


def token_jaccard(a: str, b: str) -> Decimal:
    sa, sb = set(_tokens(a)), set(_tokens(b))
    if not sa or not sb:
        return Decimal("0")
    return Decimal(len(sa & sb)) / Decimal(len(sa | sb))


def _token_hash(tok: str) -> int:
    return int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=8).digest(),
                          "big")


def simhash64(text: str) -> int:
    """64 位 SimHash；空文本返回 0（空文本应被外层挡下，DOC-003）。"""
    toks = _tokens(text)
    if not toks:
        return 0
    bits = [0] * SIMHASH_BITS
    for tok in toks:
        h = _token_hash(tok)
        for i in range(SIMHASH_BITS):
            bits[i] += 1 if (h >> i) & 1 else -1
    out = 0
    for i in range(SIMHASH_BITS):
        if bits[i] > 0:
            out |= 1 << i
    return out


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _text_of(conn: sqlite3.Connection, doc_id: str) -> str:
    r = conn.execute("SELECT title FROM official_document WHERE doc_id = ?",
                     (doc_id,)).fetchone()
    return r["title"] if r else ""


@dataclass
class NearDuplicate:
    doc_id: str
    distance: int
    jaccard: Decimal


def find_near_duplicate(conn: sqlite3.Connection, text: str,
                        recall_threshold: int = SIMHASH_RECALL_THRESHOLD,
                        confirm_min: Decimal = TOKEN_JACCARD_CONFIRM_MIN,
                        exclude_doc_id: Optional[str] = None) -> Optional[NearDuplicate]:
    """两阶段近重复检测：SimHash 召回候选，词集合 Jaccard 确认。

    返回 None = 无确认重复（应作为新文档入库并 store_simhash）。
    """
    h = simhash64(text)
    rows = conn.execute("SELECT doc_id, simhash FROM official_document"
                        " WHERE simhash IS NOT NULL").fetchall()
    best: Optional[NearDuplicate] = None
    for r in rows:
        if exclude_doc_id and r["doc_id"] == exclude_doc_id:
            continue
        d = hamming(h, int(r["simhash"]))
        if d > recall_threshold:
            continue                            # 召回阶段：太远直接跳过
        j = token_jaccard(text, _text_of(conn, r["doc_id"]))
        if j < confirm_min:
            continue                            # 确认阶段：词集合不像，不合并
        if best is None or d < best.distance:
            best = NearDuplicate(doc_id=r["doc_id"], distance=d, jaccard=j)
    return best


def store_simhash(conn: sqlite3.Connection, doc_id: str, text: str) -> int:
    h = simhash64(text)
    conn.execute("UPDATE official_document SET simhash = ? WHERE doc_id = ?",
                 (str(h), doc_id))
    conn.commit()
    return h


# ---------------------------------------------------------------------------
# 第 4 级：事件聚类
# ---------------------------------------------------------------------------

def key_numbers(text: str) -> set[str]:
    """关键数字：正文中的数（含小数）。百分比/金额/股数先归一为数字串。"""
    return set(_NUM_RE.findall(text))


def number_jaccard(a: set[str], b: set[str]) -> Decimal:
    if not a or not b:
        return Decimal("0")
    return Decimal(len(a & b)) / Decimal(len(a | b))


@dataclass
class ClusterDecision:
    action: str                     # "clustered" | "related" | "new"
    cluster_id: Optional[str] = None
    canonical_event_id: Optional[str] = None
    confidence: Optional[Decimal] = None
    reason: Optional[str] = None


def _parse(ts: str):
    from datetime import datetime
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))


def cluster_event(conn: sqlite3.Connection, event_id: str,
                  window_hours: int = DEFAULT_CLUSTER_WINDOW_HOURS,
                  jaccard_min: Decimal = DEFAULT_NUMBER_JACCARD_MIN) -> ClusterDecision:
    """第 4 级事件聚类。规则全满足 -> 并入已有簇；部分满足 -> related
    （只挂传播记录，不合并）；全不满足 -> new。

    规则：symbol 相同（空不与空聚）、event_type 相同、published_at 差
    <= window、关键数字 Jaccard >= jaccard_min。
    """
    ev = conn.execute("SELECT * FROM document_event WHERE event_id = ?",
                      (event_id,)).fetchone()
    if ev is None:
        raise KeyError(event_id)
    my_doc = conn.execute("SELECT title FROM official_document WHERE doc_id = ?",
                          (ev["doc_id"],)).fetchone()
    my_nums = key_numbers(my_doc["title"] if my_doc else "")

    candidates = conn.execute(
        "SELECT e.*, d.title AS doc_title FROM document_event e"
        " JOIN official_document d ON d.doc_id = e.doc_id"
        " WHERE e.event_id != ? AND e.symbol IS ? AND e.event_type = ?",
        (event_id, ev["symbol"], ev["event_type"])).fetchall()
    best: Optional[tuple] = None
    for cand in candidates:
        dt = abs(_parse(cand["published_at"]) - _parse(ev["published_at"]))
        within = dt.total_seconds() <= window_hours * 3600
        j = number_jaccard(my_nums, key_numbers(cand["doc_title"] or ""))
        score = j + (Decimal("1") if within else Decimal("0"))
        if best is None or score > best[0]:
            best = (score, cand, within, j)
    if best is None:
        return ClusterDecision(action="new")
    _, cand, within, j = best
    if within and j >= jaccard_min:
        row = conn.execute(
            "SELECT cluster_id FROM event_cluster_member WHERE event_id = ?",
            (cand["event_id"],)).fetchone()
        if row:
            cluster_id = row["cluster_id"]
        else:
            cluster_id = str(uuid.uuid4())
            from .db import utcnow
            conn.execute(
                "INSERT INTO event_cluster(cluster_id, canonical_event_id,"
                " merge_reason, confidence, created_at) VALUES (?,?,?,?,?)",
                (cluster_id, cand["event_id"],
                 f"第4级聚类: symbol={ev['symbol']} type={ev['event_type']}"
                 f" 窗口{window_hours}h 数字Jaccard={j}",
                 str(min(j, Decimal('0.99'))), utcnow()))
        conn.execute(
            "INSERT OR IGNORE INTO event_cluster_member(cluster_id, event_id)"
            " VALUES (?,?)", (cluster_id, event_id))
        conn.execute(
            "INSERT OR IGNORE INTO event_cluster_member(cluster_id, event_id)"
            " VALUES (?,?)", (cluster_id, cand["event_id"]))
        conn.commit()
        return ClusterDecision(action="clustered", cluster_id=cluster_id,
                               canonical_event_id=cand["event_id"],
                               confidence=j, reason=f"同一事件转载簇（Jaccard={j}）")
    return ClusterDecision(action="related",
                           reason=f"symbol/type 相同但时间窗或数字重叠不足"
                                  f"（窗内={within}, Jaccard={j}），保守保留为相关事件")
