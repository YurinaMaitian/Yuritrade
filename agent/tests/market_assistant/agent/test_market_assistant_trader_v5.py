"""v5 §22.5 合同：APPROVE/VETO/NO_DECISION + 旧合同归一化 + 原因码。"""

from __future__ import annotations

import pytest

from src.market_assistant.trader import (
    ALLOWED_ACTIONS, NO_DECISION_REASONS, ProposalError,
    build_rendered_message, parse_proposal)


def _base():
    return {"signal_id": "sig-1", "playbook_id": "big_yang_hold_v1",
            "entry_plan_id": "plan-1", "valid_until": "2026-12-31"}


def test_v5_actions_parse():
    p = parse_proposal({**_base(), "agent_action": "APPROVE"})
    assert p.decision == "APPROVE"
    p = parse_proposal({**_base(), "agent_action": "VETO", "no_decision_reason": "EVIDENCE_CONFLICT"})
    assert p.decision == "VETO"
    p = parse_proposal({**_base(), "agent_action": "NO_DECISION",
                        "no_decision_reason": "NO_VALID_SETUP"})
    assert p.decision == "NO_DECISION" and p.no_action_reason == "NO_VALID_SETUP"


def test_no_decision_reason_whitelist():
    with pytest.raises(ProposalError):
        parse_proposal({**_base(), "agent_action": "NO_DECISION",
                        "no_decision_reason": "JUST_BECAUSE"})


def test_legacy_actions_normalized():
    """旧 BUY_PROPOSAL/NO_ACTION 自动归一化到 v5 动作并留痕。"""
    p = parse_proposal({**_base(), "decision": "BUY_PROPOSAL"})
    assert p.decision == "APPROVE" and p.raw.get("legacy_normalized") is True
    p = parse_proposal({**_base(), "decision": "NO_ACTION",
                        "no_action_reason": "STALE_QUOTE"})
    assert p.decision == "NO_DECISION" and p.raw.get("legacy_normalized") is True


def test_unknown_action_rejected():
    with pytest.raises(ProposalError):
        parse_proposal({**_base(), "agent_action": "BUY_NOW"})


def test_rendered_prompt_is_v5():
    from src.market_assistant.trader import DecisionContext
    ctx = DecisionContext(
        run_id="run-1", virtual_now="2026-12-04T10:00:00+08:00",
        symbol="600176.SH", playbook_id="big_yang_hold_v1",
        playbook_version="abc123", signal_id="sig-1",
        trigger_id="trg-1", feature_snapshot_hash="feat-9")
    rendered = build_rendered_message(ctx)
    assert "template=trader_v5.0" in rendered
    assert "APPROVE" in rendered and "VETO" in rendered and "NO_DECISION" in rendered
    assert "BUY_PROPOSAL" not in rendered
    for r in NO_DECISION_REASONS:
        if r == "AGENT_TIMEOUT":
            continue                  # 系统侧原因（trader_fn 抛异常），不列给模型
        assert r in rendered          # 全部模型可选原因码列给模型
