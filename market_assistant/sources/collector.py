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


class EvidenceError(Exception):
    """证据层基础异常。"""


class EvidenceRejectedError(EvidenceError):
    """DOC-002：空文件/错误页/验证码页不得作为证据。"""


class EvidenceConflictError(EvidenceError):
    """DOC-003：不同文档内容哈希相同——可能存在解析错误或哈希冲突。"""


class EvidenceVerifyError(EvidenceError):
    """DOC-001：写后复读校验失败（字节数/路径/哈希不一致）。"""


# 错误页/验证码页/登录拦截的保守标记（小写匹配）
_ERROR_PAGE_MARKERS = (
    "验证码", "captcha", "访问过于频繁", "请输入密码", "登录后查看",
    "access denied", "request rejected", "too many requests",
    "please verify", "滑动验证", "请登录", "sign in to continue",
)


def classify_content(content: bytes) -> str:
    """返回 ok / empty / error_page（DOC-002）。"""
    if len(content) == 0:
        return "empty"
    head = content[:200_000].decode("utf-8", errors="ignore").lower()
    if any(m in head for m in _ERROR_PAGE_MARKERS):
        return "error_page"
    return "ok"


def verify_evidence(path: Path, expected_sha: str, expected_bytes: int) -> None:
    """DOC-001：写后复读校验。读回文件，字节数与 SHA-256 必须与落盘时一致。"""
    if not path.exists():
        raise EvidenceVerifyError(f"证据文件不存在: {path}")
    data = path.read_bytes()
    if len(data) != expected_bytes:
        raise EvidenceVerifyError(
            f"证据字节数不一致: 落盘 {expected_bytes} / 复读 {len(data)} ({path})")
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha:
        raise EvidenceVerifyError(f"证据 SHA-256 不一致: 落盘 {expected_sha[:12]}… / 复读 {digest[:12]}… ({path})")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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
    text: Optional[bytes] = None   # 抽取正文（可选）；DOC-004 双哈希用


@dataclass
class CollectedDocument:
    doc_id: str
    dedup_key: str
    is_new: bool
    content_version: int = 1


def save_evidence(evidence_root: Path, source_id: str, content: bytes,
                  content_type: str = "text/html") -> tuple[str, Path, int]:
    """原始证据落盘 + 写后复读校验（DOC-001），返回 (sha256, 路径, 字节数)。"""
    digest = sha256_bytes(content)
    ext = ".pdf" if "pdf" in (content_type or "").lower() else ".html"
    rel = Path(source_id) / f"{digest}{ext}"
    dest = evidence_root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():            # 同内容只写一次
        dest.write_bytes(content)
        verify_evidence(dest, digest, len(content))   # 写后复读
    else:
        verify_evidence(dest, digest, len(content))   # 既有文件同样校验
    return digest, dest, len(content)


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
        """证据链全流程（DOC-001~004）：

        分类拦截 → 去重 → 同哈希冲突检测 → 落盘+复读校验 →
        库登记（含 raw_bytes/text_sha256/时间戳）→ evidence_file 登记。
        同一 dedup_key 出现不同 text_sha256 时创建 document_content_version。
        """
        if not doc.published_at:
            raise ValueError("无确切发布日期的文档不得入库（EV-001）")
        # DOC-002：空文件/错误页/验证码页阻断
        cls = classify_content(doc.content)
        if cls != "ok":
            record_heartbeat(self.conn, doc.source_id, error=f"content_class={cls}")
            self._audit("evidence_rejected", {"class": cls, "url": doc.source_url})
            raise EvidenceRejectedError(f"内容被拦截（{cls}），不得作为证据: {doc.source_url}")
        key = dedup_key(doc.source_id, doc.title, doc.published_at)
        now = utcnow()
        text_sha = sha256_bytes(doc.text) if doc.text else None
        row = self.conn.execute(
            "SELECT doc_id, text_sha256 FROM official_document WHERE dedup_key = ?",
            (key,)).fetchone()
        if row is not None:
            # DOC-004：同一文档内容版本变化
            old_sha = row["text_sha256"]
            if text_sha and old_sha and text_sha != old_sha:
                self._bump_content_version(row["doc_id"], text_sha, doc.published_at, now)
                record_heartbeat(self.conn, doc.source_id, new_document=False)
                return CollectedDocument(row["doc_id"], key, is_new=False,
                                         content_version=2)
            record_heartbeat(self.conn, doc.source_id, new_document=False)
            return CollectedDocument(row["doc_id"], key, is_new=False)
        digest = sha256_bytes(doc.content)
        # DOC-003：不同 URL 同内容哈希 → 阻断 + 告警
        conflict = self.conn.execute(
            "SELECT doc_id, source_url FROM official_document WHERE sha256 = ?",
            (digest,)).fetchone()
        if conflict is not None and conflict["source_url"] != doc.source_url:
            self._audit("evidence_hash_conflict",
                        {"sha256": digest, "existing_url": conflict["source_url"],
                         "new_url": doc.source_url})
            raise EvidenceConflictError(
                "不同文档内容哈希相同（DOC-003 阻断）: "
                f"existing={conflict['source_url']} new={doc.source_url}")
        # DOC-001：落盘 + 复读校验
        digest2, path, byte_count = save_evidence(
            self.evidence_root, doc.source_id, doc.content, doc.content_type)
        assert digest2 == digest
        doc_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO official_document(doc_id, source_id, source_url, sha256, path,"
            " content_type, published_at, title, fetched_at, dedup_key,"
            " raw_bytes, text_sha256, first_seen_at, available_at, visible_at,"
            " content_version_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (doc_id, doc.source_id, doc.source_url, digest, str(path), doc.content_type,
             doc.published_at, doc.title, now, key,
             byte_count, text_sha, now, doc.published_at, now, doc.published_at))
        self.conn.execute(
            "INSERT INTO evidence_file(evidence_id, doc_id, path, byte_count, sha256,"
            " media_type, verified, verified_at, created_at) VALUES (?,?,?,?,?,?,1,?,?)",
            (str(uuid.uuid4()), doc_id, str(path), byte_count, digest,
             doc.content_type, now, now))
        if text_sha:
            self.conn.execute(
                "INSERT INTO document_content_version(content_version_id, doc_id, version,"
                " text_sha256, content_version_at, created_at) VALUES (?,?,1,?,?,?)",
                (str(uuid.uuid4()), doc_id, text_sha, doc.published_at, now))
        self.conn.commit()
        record_heartbeat(self.conn, doc.source_id, new_document=True)
        return CollectedDocument(doc_id, key, is_new=True)

    def _bump_content_version(self, doc_id: str, text_sha: str,
                              content_version_at: str, now: str) -> None:
        row = self.conn.execute(
            "SELECT MAX(version) AS v FROM document_content_version WHERE doc_id = ?",
            (doc_id,)).fetchone()
        version = (row["v"] or 0) + 1
        self.conn.execute(
            "INSERT INTO document_content_version(content_version_id, doc_id, version,"
            " text_sha256, content_version_at, created_at) VALUES (?,?,?,?,?,?)",
            (str(uuid.uuid4()), doc_id, version, text_sha, content_version_at, now))
        self.conn.execute(
            "UPDATE official_document SET text_sha256 = ?, content_version_at = ?,"
            " visible_at = ? WHERE doc_id = ?",
            (text_sha, content_version_at, now, doc_id))
        self.conn.commit()
        self._audit("content_version_bumped",
                    {"doc_id": doc_id, "version": version})

    def _audit(self, action: str, detail: dict) -> None:
        from ..db import audit as _audit_fn
        _audit_fn(self.conn, action, actor="collector", detail=detail)