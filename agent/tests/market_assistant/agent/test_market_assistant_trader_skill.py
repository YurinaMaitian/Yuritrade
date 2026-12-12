"""§8.9 第 1 级：explain_only skill 注入与版本化。"""

from __future__ import annotations

from pathlib import Path

from src.market_assistant.trader import (
    DecisionContext, TEMPLATE_VERSION, _skill_version, render_with_skill)


def _ctx():
    return DecisionContext(
        run_id="run-1", virtual_now="2026-12-05T10:00:00+08:00",
        symbol="600176.SH", playbook_id="big_yang_hold_v1",
        playbook_version="abc123", signal_id="sig-1",
        trigger_id="trg-1", feature_snapshot_hash="feat-9")


def test_skill_injected_and_versioned(tmp_path):
    skill = tmp_path / "skill.md"
    skill.write_text("# 缠论 explain_only\n中枢解释词汇", encoding="utf-8")
    rendered, ver = render_with_skill(_ctx(), skill_path=skill)
    assert "缠论 explain_only" in rendered
    assert ver.startswith("base@skill:") and ver != TEMPLATE_VERSION
    # 内容变 → 版本变（审计可重建当时提示词）
    skill.write_text("# 缠论 explain_only v2", encoding="utf-8")
    _, ver2 = render_with_skill(_ctx(), skill_path=skill)
    assert ver2 != ver


def test_explain_only_notice_present(tmp_path):
    skill = tmp_path / "s.md"
    skill.write_text("词汇表", encoding="utf-8")
    rendered, _ = render_with_skill(_ctx(), skill_path=skill)
    assert "explain_only" in rendered
    assert "不构成 APPROVE 依据" in rendered


def test_missing_skill_falls_back(tmp_path):
    rendered, ver = render_with_skill(_ctx(), skill_path=tmp_path / "nope.md")
    assert ver == TEMPLATE_VERSION          # 回退基础模板不阻断
    assert "词汇表" not in rendered


def test_output_contract_unchanged_with_skill(tmp_path):
    """CHAN-003：skill 注入后输出合同不变（仍三选一+引用计划）。"""
    from src.market_assistant.trader import parse_proposal
    skill = tmp_path / "s.md"
    skill.write_text("skill", encoding="utf-8")
    rendered, _ = render_with_skill(_ctx(), skill_path=skill)
    assert "APPROVE" in rendered and "agent_action" in rendered
    p = parse_proposal({"agent_action": "NO_DECISION",
                        "no_decision_reason": "NO_VALID_SETUP",
                        "signal_id": "s", "playbook_id": "b",
                        "entry_plan_id": "p"})
    assert p.decision == "NO_DECISION"      # 合同与 skill 无关
