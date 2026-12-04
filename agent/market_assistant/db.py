"""assistant.db：独立 SQLite WAL 数据库（规格 2.3 / 16）。

原始 PDF/HTML/JSON 不落库（落受控运行目录），本库只存元数据、哈希、
路径和账目。P0 只建运维与安全所需的核心表；业务表随 P2~P5 阶段
以新迁移版本追加，不得改写已发布迁移。

所有资金相关计算使用 Decimal/整数最小货币单位，本层不提供浮点
账目列。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

SCHEMA_VERSION = 1

# P0 迁移：运维、审计、日历、版本化证券规则、来源心跳。
# 后续阶段（P2 documents/events、P3 broker、P4 real_portfolio、P5
# fundamentals/relations）各自新增迁移版本。
_SCHEMA_P0 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS experiment_config (
    experiment_id TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    params_json   TEXT NOT NULL,           -- AssistantConfig 序列化快照
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    actor       TEXT NOT NULL,             -- user/agent/system
    action      TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS data_source (
    source_id   TEXT PRIMARY KEY,          -- 如 cninfo_sse / gov_policy
    tier        INTEGER NOT NULL,          -- L1=1 L2=2 L3=3
    base_url    TEXT NOT NULL,
    enabled     INTEGER NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS source_checkpoint (
    source_id     TEXT NOT NULL,
    checkpoint_key TEXT NOT NULL,
    value         TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (source_id, checkpoint_key)
);

CREATE TABLE IF NOT EXISTS source_heartbeat (
    source_id            TEXT PRIMARY KEY,
    last_success_at      TEXT,
    last_new_document_at TEXT,
    last_error           TEXT,
    updated_at           TEXT
);

CREATE TABLE IF NOT EXISTS trading_calendar (
    trade_date TEXT NOT NULL,              -- YYYY-MM-DD（交易所当地日期）
    market     TEXT NOT NULL,              -- cn_a / us / hk
    is_open    INTEGER NOT NULL,
    source     TEXT NOT NULL DEFAULT 'manual_fixture',
    PRIMARY KEY (trade_date, market)
);

CREATE TABLE IF NOT EXISTS instrument_rule (
    symbol     TEXT NOT NULL,
    market     TEXT NOT NULL,
    version    INTEGER NOT NULL,
    valid_from TEXT NOT NULL,              -- 生效日期（含）
    valid_to   TEXT,                       -- 失效日期（含）；NULL=当前有效
    rule_json  TEXT NOT NULL,              -- 涨跌幅/最小申报单位/T+1 或回转规则等
    source     TEXT NOT NULL DEFAULT 'manual_fixture',
    PRIMARY KEY (symbol, market, version)
);

CREATE TABLE IF NOT EXISTS system_metric (
    name       TEXT NOT NULL,
    at         TEXT NOT NULL,
    value_json TEXT NOT NULL,
    PRIMARY KEY (name, at)
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def open_db(path: Path) -> sqlite3.Connection:
    """打开（必要时创建）assistant.db，启用 WAL 与外键。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    """按版本应用迁移；幂等，可重复调用。"""
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    current = int(row[0])
    if current < 1:
        conn.executescript(_SCHEMA_P0)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (1, utcnow()),
        )
    conn.commit()


def audit(
    conn: sqlite3.Connection,
    action: str,
    actor: str = "system",
    detail: Optional[dict[str, Any]] = None,
) -> None:
    """写审计日志（append-only，无更新/删除入口）。"""
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, detail_json) VALUES (?, ?, ?, ?)",
        (utcnow(), actor, action, json.dumps(detail or {}, ensure_ascii=False)),
    )
    conn.commit()


def record_metric(conn: sqlite3.Connection, name: str, value: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO system_metric(name, at, value_json) VALUES (?, ?, ?)",
        (name, utcnow(), json.dumps(value, ensure_ascii=False)),
    )
    conn.commit()


def insert_calendar_day(conn: sqlite3.Connection, trade_date: str, market: str, is_open: bool, source: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO trading_calendar(trade_date, market, is_open, source) VALUES (?, ?, ?, ?)",
        (trade_date, market, 1 if is_open else 0, source),
    )
    conn.commit()


def is_trading_day(conn: sqlite3.Connection, trade_date: str, market: str) -> Optional[bool]:
    """查询交易日历；无记录返回 None（调用方必须 fail-closed，不得猜）。"""
    row = conn.execute(
        "SELECT is_open FROM trading_calendar WHERE trade_date = ? AND market = ?",
        (trade_date, market),
    ).fetchone()
    if row is None:
        return None
    return bool(row["is_open"])


def get_instrument_rule(conn: sqlite3.Connection, symbol: str, market: str, on_date: str) -> Optional[dict[str, Any]]:
    """取某日期点上有效的证券规则版本；无有效版本返回 None。

    ETF 等品种不得与股票共用硬编码规则——调用方拿到 rule_json 自行
    判断；未知规则禁止新订单。
    """
    row = conn.execute(
        "SELECT rule_json FROM instrument_rule "
        "WHERE symbol = ? AND market = ? AND valid_from <= ? "
        "AND (valid_to IS NULL OR valid_to >= ?) "
        "ORDER BY version DESC LIMIT 1",
        (symbol, market, on_date, on_date),
    ).fetchone()
    if row is None:
        return None
    return json.loads(row["rule_json"])


__all__ = [
    "SCHEMA_VERSION",
    "open_db",
    "migrate",
    "audit",
    "record_metric",
    "insert_calendar_day",
    "is_trading_day",
    "get_instrument_rule",
    "utcnow",
]
