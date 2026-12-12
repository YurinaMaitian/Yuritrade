"""P0 验收测试：配置校验、安全封闭、assistant.db 迁移。"""
from pathlib import Path
import pydantic
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant import safety as ma_safety
from src.market_assistant.config import (
    AssistantConfig, ConfigError, LiveTradingConfigError, validate_proposal,
)


# ---- 配置默认值 ----
def test_config_defaults_match_spec():
    cfg = AssistantConfig()
    assert cfg.mode == "research_only"
    assert cfg.paper.initial_cash == 100000
    assert cfg.paper.minimum_commission_scope == "per_order"
    assert cfg.llm.daily_budget_cny == 20


# ---- SEC-001：所有入口开启真实交易均 fail-closed ----
def _assert_blocked(excinfo):
    # pydantic v2 将校验器异常包装为 ValidationError，按消息标记断言
    assert "SEC-001" in str(excinfo.value)


def test_sec001_config_entry_blocked():
    with pytest.raises(pydantic.ValidationError) as e1:
        AssistantConfig(live_trading_enabled=True)
    _assert_blocked(e1)
    with pytest.raises(pydantic.ValidationError) as e2:
        AssistantConfig(live_broker_connectors_enabled=True)
    _assert_blocked(e2)


def test_sec001_yaml_proposal_blocked():
    bad = "live_trading_enabled: true"
    errors = validate_proposal(bad)
    assert errors and not validate_proposal("mode: research_only")


def test_sec001_tool_entry_blocked():
    with pytest.raises(ma_safety.LiveTradingBlockedError):
        ma_safety.submit_live_order(symbol="600176.SH", side="buy", qty=100)


def test_sec001_safety_status_all_closed():
    status = ma_safety.safety_status(AssistantConfig())
    assert status["live_trading_enabled"] is False
    assert status["live_order_entry"] == "fail_closed"


# ---- 其他配置红线 ----
def test_bypass_access_controls_never_allowed():
    with pytest.raises(pydantic.ValidationError) as exc:
        AssistantConfig(collection={"bypass_access_controls": True})
    assert "bypass_access_controls" in str(exc.value)


def test_disk_thresholds_must_be_ordered():
    with pytest.raises(pydantic.ValidationError) as exc:
        AssistantConfig(operations={"disk_warn_pct": 90, "disk_stop_nonessential_pct": 80,
                                    "disk_fail_closed_pct": 85})
    assert "warn < stop < fail_closed" in str(exc.value)


# ---- assistant.db ----
@pytest.fixture
def conn(tmp_path: Path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    yield c
    c.close()


def test_db_wal_and_idempotent_migrate(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    ma_db.migrate(conn)  # 幂等
    v = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    assert v == ma_db.SCHEMA_VERSION  # 随迁移版本演进（v2=broker 账目六表）


def test_db_calendar_unknown_returns_none(conn):
    assert ma_db.is_trading_day(conn, "2026-12-07", "cn_a") is None
    ma_db.insert_calendar_day(conn, "2026-12-07", "cn_a", True, "manual_fixture")
    assert ma_db.is_trading_day(conn, "2026-12-07", "cn_a") is True
    ma_db.insert_calendar_day(conn, "2026-12-05", "cn_a", False, "manual_fixture")
    assert ma_db.is_trading_day(conn, "2026-12-05", "cn_a") is False


def test_db_instrument_rule_versioned(conn):
    conn.execute(
        "INSERT INTO instrument_rule VALUES ('515880.SH','cn_a',1,'2026-01-01',NULL,"
        "'{\"t1\": false, \"lot\": 100}','manual_fixture')"
    )
    rule = ma_db.get_instrument_rule(conn, "515880.SH", "cn_a", "2026-12-01")
    assert rule["t1"] is False  # ETF 不与股票共用硬编码（PT-T1-003 基础）
    assert ma_db.get_instrument_rule(conn, "000823.SZ", "cn_a", "2026-12-01") is None


def test_db_audit_append_only(conn):
    ma_db.audit(conn, "test_action", actor="pytest", detail={"k": 1})
    rows = conn.execute("SELECT action, detail_json FROM audit_log").fetchall()
    assert len(rows) == 1 and rows[0]["action"] == "test_action"
