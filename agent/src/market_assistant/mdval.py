"""分钟数据源验证（规格 v4 §4.7 / MD-001~008）。

状态机：not_tested → passed_fixture → passed_sample → approved_forward /
approved_archive；rejected / expired 任意点可达。未达 approved_* 不得
进入正式前向或冻结史料。验证记录不可篡改（发现错误新建版本）。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Optional

from .db import utcnow

STATUSES = ("not_tested", "passed_fixture", "passed_sample",
            "approved_forward", "approved_archive", "rejected", "expired")


@dataclass
class ValidationResult:
    source_id: str
    adapter_version: str
    permission_status: str
    sample_symbols: list[str] = field(default_factory=list)
    expected_bar_count: Optional[int] = None
    actual_bar_count: Optional[int] = None
    discrepancy_report: str = ""
    timestamp_convention: str = ""
    volume_unit: str = ""
    price_caliber: str = "raw"
    proposed_status: str = "passed_sample"


class ValidationError(Exception):
    pass


def record_validation(conn: sqlite3.Connection, r: ValidationResult) -> str:
    """落库并强制口径纪律：非 raw 直接拒绝；空数据不得当通过。"""
    if r.price_caliber != "raw":
        raise ValidationError("MD-005：成交口径必须为 raw")
    if r.permission_status == "denied":
        r.proposed_status = "rejected"
    if r.actual_bar_count is not None and r.expected_bar_count is not None:
        if r.actual_bar_count == 0 and r.expected_bar_count > 0:
            raise ValidationError("MD-006：空数据不得标记为已验证覆盖")
        if r.actual_bar_count != r.expected_bar_count and not r.discrepancy_report:
            raise ValidationError("MD-004：bar 数差异必须附差异报告")
    if r.proposed_status not in STATUSES:
        raise ValidationError(f"状态必须是 {STATUSES}")
    payload = json.dumps(r.__dict__, ensure_ascii=False, sort_keys=True, default=str)
    vid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO data_source_validation(validation_id, source_id,"
        " adapter_version, permission_status, sample_symbols, frequency,"
        " expected_bar_count, actual_bar_count, discrepancy_report,"
        " timestamp_convention, volume_unit, price_caliber, evidence_hash,"
        " checked_at, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (vid, r.source_id, r.adapter_version, r.permission_status,
         json.dumps(r.sample_symbols), "", r.expected_bar_count,
         r.actual_bar_count, r.discrepancy_report, r.timestamp_convention,
         r.volume_unit, r.price_caliber,
         hashlib.sha256(payload.encode()).hexdigest(), utcnow(),
         r.proposed_status))
    conn.commit()
    return vid


def is_approved(conn: sqlite3.Connection, source_id: str,
                need: str = "approved_forward") -> bool:
    row = conn.execute(
        "SELECT status FROM data_source_validation WHERE source_id=?"
        " ORDER BY checked_at DESC, rowid DESC LIMIT 1", (source_id,)).fetchone()
    if row is None:
        return False
    if row["status"] in ("rejected", "expired"):
        return False
    order = {"not_tested": 0, "passed_fixture": 1, "passed_sample": 2,
             "approved_forward": 3, "approved_archive": 3}
    return order.get(row["status"], 0) >= order[need]
