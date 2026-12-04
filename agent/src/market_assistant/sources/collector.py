"""来源采集器：拉取 → 证据落盘 → 去重 → 事件化。"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ..db import utcnow

Fetcher = Callable[[str], tuple[bytes, str]]  # url -> (content, content_type)


def default_evidence_root() -> Path:
    return Path.home() / ".vibe-trading" / "market_assistant" / "evidence"


def normalize_title(title: str) -> str:
    """标题规范化：去空白/全半角差异后用于去重。"""
    return re.sub(r"\s+", "", title).lower().replace("（", "(").replace("）", ")")


def dedup_key(source_id: str, title: str, published_at: str) -> str:
    raw = f"{source_id}|{normalize_title(title)}|{published_at}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class RawDocument:
    source_id: str
    source_url: str
    title: str
    published_at: str      # YYYY-MM-DD 或 ISO 时间；无确切日期不得入库
    content: bytes
    content_type: str


@dataclass
class CollectedDocument:
    doc_id: str
    dedup_key: str
    is_new: bool


def save_evidence(evidence_root: Path, source_id: str, content: bytes) -> tuple[str, Path]:
    """原始证据落盘，返回 (sha256, 相对路径)。路径只含哈希，不含标题（防注入）。"""
    digest = hashlib.sha256(content).hexdigest()
    ext = ".html"
    rel = Path(source_id) / f"{digest}{ext}"
    dest = evidence_root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():            # 同内容只写一次
        dest.write_bytes(content)
    return digest, dest


def record_heartbeat(conn: sqlite3.Connection, source_id: str, error: Optional[str] = None,
                     new_document: bool = False) -> None:
    row = conn.execute(
        "SELECT last_new_document_at FROM source_heartbeat WHERE source_id = ?",
        (source_id,)).fetchone()
    new_at = utcnow() if new_document else (row["last_new_document_at"] if row else None)
    conn.execute(
        "INSERT INTO source_heartbeat(source_id, last_success_at, last_new_document_at, last_error, updated_at)"
        " VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(source_id) DO UPDATE SET last_success_at=excluded.last_success_at,"
        " last_new_document_at=COALESCE(excluded.last_new_document_at, last_new_document_at),"
        " last_error=excluded.last_error, updated_at=excluded.updated_at",
        (source_id, utcnow(), new_at, error, utcnow()))
    conn.commit()


class Collector:
    """单来源采集器。fetcher 注入以便测试；生产路径用受控 httpx 实现。"""

    def __init__(self, conn: sqlite3.Connection, evidence_root: Optional[Path] = None,
                 fetcher: Optional[Fetcher] = None):
        self.conn = conn
        self.evidence_root = evidence_root or default_evidence_root()
        self.fetcher = fetcher

    def get_checkpoint(self, source_id: str, key: str) -> Optional[str]:
        row = self.conn.execute(
            "SELECT value FROM source_checkpoint WHERE source_id = ? AND checkpoint_key = ?",
            (source_id, key)).fetchone()
        return row["value"] if row else None

    def set_checkpoint(self, source_id: str, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO source_checkpoint(source_id, checkpoint_key, value, updated_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT(source_id, checkpoint_key) DO UPDATE SET value=excluded.value,"
            " updated_at=excluded.updated_at",
            (source_id, key, value, utcnow()))
        self.conn.commit()

    def ingest(self, doc: RawDocument) -> CollectedDocument:
        """证据落盘 + 去重入库。返回是否新文档。"""
        if not doc.published_at:
            raise ValueError("无确切发布日期的文档不得入库（EV-001）")
        key = dedup_key(doc.source_id, doc.title, doc.published_at)
        row = self.conn.execute(
            "SELECT doc_id FROM official_document WHERE dedup_key = ?", (key,)).fetchone()
        if row is not None:
            record_heartbeat(self.conn, doc.source_id, new_document=False)
            return CollectedDocument(row["doc_id"], key, is_new=False)
        digest, path = save_evidence(self.evidence_root, doc.source_id, doc.content)
        doc_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO official_document(doc_id, source_id, source_url, sha256, path,"
            " content_type, published_at, title, fetched_at, dedup_key)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (doc_id, doc.source_id, doc.source_url, digest, str(path), doc.content_type,
             doc.published_at, doc.title, utcnow(), key))
        self.conn.commit()
        record_heartbeat(self.conn, doc.source_id, new_document=True)
        return CollectedDocument(doc_id, key, is_new=True)
