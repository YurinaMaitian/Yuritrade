"""P6A 第三批：Trader 合同 + 数据源验证（AGT-004~011 / MD-001~008 核心子集）。"""
from pathlib import Path
import json
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.trader import (
    DecisionContext, ProposalError, build_rendered_message, parse_proposal,
    validate_proposal_against_context, audit_call, ALLOWED_DECISIONS,
)
from src.market_assistant import mdval as V


@pytest.fixture
def conn(tmp_path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    yield c
    c.close()


def ctx(**kw):
    base = dict(run_id="run-1", virtual_now="2026-12-04T10:00:00+08:00",
                symbol="600176.SH", playbook_id="big_yang_hold_v1",
                playbook_version="abc123", signal_id="sig-1",
                trigger_id="trg-1", feature_snapshot_hash="feat-9")
    base.update(kw)
    return DecisionContext(**base)


# ---- AGT-005：无注册 Playbook/有效 signal/EntryPlan 不得 BUY ----
def test_agt005_buyp_without_plan_rejected(conn):
    raw = {"decision": "BUY_PROPOSAL", "signal_id": "sig-1",
           "playbook_id": "big_yang_hold_v1", "entry_plan_id": None}
    with pytest.raises(ProposalError):
        validate_proposal_against_context(parse_proposal(raw), ctx())
    raw2 = {"decision": "BUY_PROPOSAL", "signal_id": "sig-1",
            "playbook_id": "big_yang_hold_v1", "entry_plan_id": "plan-1"}
    p = parse_proposal(raw2)
    validate_proposal_against_context(p, ctx())   # 有 plan id 即可过第一层（计划存在性由订单转换器查）
    # 上下文里没有 signal → 拒绝
    with pytest.raises(ProposalError):
        validate_proposal_against_context(p, ctx(signal_id=None))


# ---- AGT-006：编造价格/数量不进订单（schema 层就没有这些字段的自由） ----
def test_agt006_no_free_numbers():
    with pytest.raises(ProposalError):
        parse_proposal({"decision": "BUY_WHATEVER"})
    with pytest.raises(ProposalError):
        parse_proposal({"decision": "NO_ACTION", "no_action_reason": "因为感觉不对"})
    # WATCH/NO_ACTION 合法路径
    p = parse_proposal({"decision": "NO_ACTION", "no_action_reason": "NO_VALID_SETUP"})
    assert p.no_action_reason == "NO_VALID_SETUP"


# ---- AGT-004/011：提示词审计留痕 + 渲染消息含模板版本与上下文 ----
def test_agt004_prompt_audit(conn):
    c = ctx()
    rendered = build_rendered_message(c)
    assert "template=trader_v4.1" in rendered and "big_yang_hold_v1" in rendered
    assert "不得自行修改 EntryPlan" in rendered
    audit_call(conn, "run-1", c, rendered, {"decision": "WATCH"}, ok=True)
    row = conn.execute("SELECT * FROM model_context_snapshot WHERE context_kind='trader_decision'").fetchone()
    assert row is not None
    payload = json.loads(row["content_json"])
    assert payload["template_version"] == "trader_v4.1"
    assert payload["decision_context"]["symbol"] == "600176.SH"
    assert row["content_hash"]  # 可重建可校验


# ---- MD-001/005/006：验证状态机纪律 ----
def test_md_validation_discipline(conn):
    # 非 raw 口径拒绝（MD-005）
    with pytest.raises(V.ValidationError):
        V.record_validation(conn, V.ValidationResult(
            source_id="sina_min", adapter_version="v1", permission_status="granted",
            price_caliber="adjusted"))
    # 空数据不得当覆盖（MD-006）
    with pytest.raises(V.ValidationError):
        V.record_validation(conn, V.ValidationResult(
            source_id="sina_min", adapter_version="v1", permission_status="granted",
            expected_bar_count=240, actual_bar_count=0))
    # bar 差异必须附报告（MD-004）
    with pytest.raises(V.ValidationError):
        V.record_validation(conn, V.ValidationResult(
            source_id="sina_min", adapter_version="v1", permission_status="granted",
            expected_bar_count=240, actual_bar_count=238))
    # 正常路径：差异有报告 → passed_sample
    vid = V.record_validation(conn, V.ValidationResult(
        source_id="sina_min", adapter_version="v1", permission_status="granted",
        sample_symbols=["600176"], expected_bar_count=240, actual_bar_count=238,
        discrepancy_report="午休 2 根缺失", timestamp_convention="bar_end+08:00",
        volume_unit="share", proposed_status="passed_sample"))
    assert not V.is_approved(conn, "sina_min")          # passed_sample 未达 approved
    V.record_validation(conn, V.ValidationResult(
        source_id="sina_min", adapter_version="v1", permission_status="granted",
        sample_symbols=["600176", "000823"], expected_bar_count=240, actual_bar_count=240,
        timestamp_convention="bar_end+08:00", volume_unit="share",
        proposed_status="approved_forward"))
    assert V.is_approved(conn, "sina_min")
    # 权限被拒 → rejected，不批准
    V.record_validation(conn, V.ValidationResult(
        source_id="tushare_min", adapter_version="v1", permission_status="denied"))
    assert not V.is_approved(conn, "tushare_min")
    # 未验证源（MD-001）
    assert not V.is_approved(conn, "unknown_src")
