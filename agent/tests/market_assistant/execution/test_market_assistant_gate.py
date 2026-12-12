"""MD-001 门禁接线：quotes.check_source_approved strict/warn 行为。"""
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant import mdval as V
from src.market_assistant.adapters.quotes import check_source_approved


@pytest.fixture
def conn(tmp_path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    yield c
    c.close()


def test_gate_blocks_unapproved_strict(conn):
    with pytest.raises(RuntimeError):
        check_source_approved(conn, "em_min", strict=True)
    # warn 模式不抛（返回 False），供研究降级
    assert check_source_approved(conn, "em_min", strict=False) is False


def test_gate_passes_after_approval(conn):
    V.record_validation(conn, V.ValidationResult(
        source_id="sina_min", adapter_version="v1", permission_status="granted",
        expected_bar_count=240, actual_bar_count=240,
        timestamp_convention="bar_end+08:00", volume_unit="share",
        proposed_status="approved_forward"))
    assert check_source_approved(conn, "sina_min", strict=True) is True
