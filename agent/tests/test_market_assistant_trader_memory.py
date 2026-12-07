"""§22.11 / MEM-001~005：五类记忆闸门与 as-of 检索。"""

from __future__ import annotations

from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant.trader_memory import (
    MemoryError, approve_memory, cite_memories, cited_memory_ids,
    reflection_to_proposal, retrieve, write_memory)


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def test_type_specific_write_gates(tmp_path):
    """MEM-001：类型专属闸门——working 要 TTL+run，semantic 要证据，
    user_profile/procedural 进 pending 等审批。"""
    c = _conn(tmp_path)
    with pytest.raises(MemoryError):
        write_memory(c, "working", "缓存", run_id="r1")          # 缺 TTL
    with pytest.raises(MemoryError):
        write_memory(c, "working", "缓存", valid_to="2026-12-07")  # 缺 run
    with pytest.raises(MemoryError):
        write_memory(c, "semantic", "规则")                        # 缺证据
    mid = write_memory(c, "working", "候选清单缓存", run_id="r1",
                       valid_to="2099-01-01")
    assert mid
    pid_ = write_memory(c, "user_profile", "偏好低波动", source_ids=["conv-1"])
    row = c.execute("SELECT approval_status FROM trader_memory WHERE"
                    " memory_id=?", (pid_,)).fetchone()
    assert row[0] == "pending"                              # MEM-004
    with pytest.raises(MemoryError):
        approve_memory(c, mid, actor="user")               # working 无需审批


def test_user_profile_requires_approval(tmp_path):
    """MEM-004：画像必须人工确认后才可检索到。"""
    c = _conn(tmp_path)
    mid = write_memory(c, "user_profile", "偏好尾盘操作", source_ids=["c1"], known_from="2026-12-01")
    r0 = retrieve(c, "2026-12-06", "run-x", types=("user_profile",))
    assert [m["memory_id"] for m in r0.memories] == []    # pending 不可见
    approve_memory(c, mid, actor="user")
    r1 = retrieve(c, "2026-12-06", "run-x", types=("user_profile",))
    assert [m["memory_id"] for m in r1.memories] == [mid]


def test_as_of_blocks_future_memories(tmp_path):
    """MEM-002：晚于 as_of 形成的记忆被拒+审计计数。"""
    c = _conn(tmp_path)
    write_memory(c, "semantic", "规则A", source_ids=["s1"],
                 known_from="2026-12-01")
    write_memory(c, "semantic", "规则B", source_ids=["s2"],
                 known_from="2026-12-05")        # 未来可知
    r = retrieve(c, "2026-12-03", "run-1", types=("semantic",))
    titles = [m["content"] for m in r.memories]
    assert titles == ["规则A"] and r.blocked_future == 1
    n = c.execute("SELECT COUNT(*) FROM audit_log WHERE"
                  " action='future_memory_blocked'").fetchone()[0]
    assert n == 1


def test_semantic_global_episodic_run_scoped(tmp_path):
    """semantic/user_profile 跨 run；episodic 严格 run 隔离。"""
    c = _conn(tmp_path)
    write_memory(c, "semantic", "全市场规则", source_ids=["s"], known_from="2026-12-01")
    write_memory(c, "episodic", "runA 的翻转记录", run_id="runA",
                 known_from="2026-12-01")
    rA = retrieve(c, "2026-12-06", "runA")
    assert len(rA.memories) == 2               # semantic 全局 + 本 run 情节
    rB = retrieve(c, "2026-12-06", "runB")
    contents = [m["content"] for m in rB.memories]
    assert "全市场规则" in contents and "runA 的翻转记录" not in contents


def test_reflection_becomes_proposal_not_semantic(tmp_path):
    """MEM-003：反思只生成改进提案，不得直写语义记忆。"""
    c = _conn(tmp_path)
    pid = reflection_to_proposal(c, "建议把止损从2ATR改到1.5ATR",
                                 "review-9", "risk_param")
    assert pid.startswith("PROP-")
    n = c.execute("SELECT COUNT(*) FROM audit_log WHERE"
                  " action='improvement_proposal_created'").fetchone()[0]
    assert n == 1
    assert c.execute("SELECT COUNT(*) FROM trader_memory WHERE"
                     " memory_type='semantic'").fetchone()[0] == 0


def test_citation_visibility(tmp_path):
    """MEM-005：决策引用的记忆可查；空引用被拒。"""
    c = _conn(tmp_path)
    mid = write_memory(c, "semantic", "规则C", source_ids=["s3"])
    with pytest.raises(MemoryError):
        cite_memories(c, "dec-1", [])
    cite_memories(c, "dec-1", [mid])
    assert cited_memory_ids(c, "dec-1") == [mid]
