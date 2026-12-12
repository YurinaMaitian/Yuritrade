"""RVW-004 / AGT-014 / §22.13：Reviewer 两阶段盲审与权限边界。"""

from __future__ import annotations

from pathlib import Path

import pytest

import src.market_assistant.db as ma_db
from src.market_assistant.reviewer import (
    enqueue_flip_review, enqueue_reconfirm_review, queue,
    resolve_reviewer_model, review_pending_marker, submit_verdict)


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


def test_queue_dedup_and_complete(tmp_path):
    """同 ref 未结案只列一次；结案后不再出现。"""
    c = _conn(tmp_path)
    enqueue_flip_review(c, "view-1", ["e1"])
    enqueue_flip_review(c, "view-1", ["e1"])     # 重复入队
    qs = queue(c)
    assert len(qs) == 1 and qs[0].ref_id == "view-1"
    submit_verdict(c, qs[0].task_id, "uphold", "证据链完整",
                   phase="blind", reviewer_model="deepseek-r1")
    assert queue(c) == []


def test_two_phase_blind_discipline(tmp_path):
    """§22.13：blind 阶段引用原 Trader 结论 → 拒。"""
    c = _conn(tmp_path)
    tid = enqueue_reconfirm_review(c, "dec-9", ["ev-new"])
    with pytest.raises(ValueError):
        submit_verdict(c, tid, "overturn", "trader 结论太草率",
                       phase="blind", reviewer_model="deepseek-r1")
    submit_verdict(c, tid, "overturn", "新事件版本改变基本面假设",
                   phase="blind", reviewer_model="deepseek-r1")


def test_cheap_worker_cannot_impersonate(tmp_path):
    """AGT-014：cheap_worker 冒充强审阅 → 拒；缺失角色 → review_pending。"""
    c = _conn(tmp_path)
    tid = enqueue_flip_review(c, "view-2", ["e"])
    with pytest.raises(ValueError):
        submit_verdict(c, tid, "uphold", "x", reviewer_model="cheap_worker")
    assert resolve_reviewer_model(c) is None or         "cheap" not in (resolve_reviewer_model(c) or "")
    review_pending_marker(c, tid, "reviewer_strong 未绑定")
    n = c.execute("SELECT COUNT(*) FROM audit_log WHERE action='review_pending'"
                  ).fetchone()[0]
    assert n == 1


def test_verdict_writes_audit_only(tmp_path):
    """RVW-004：Reviewer 只落审计——业务表零写入。"""
    c = _conn(tmp_path)
    tid = enqueue_flip_review(c, "view-3", ["e"])
    submit_verdict(c, tid, "overturn", "无新证据翻转不成立",
                   phase="with_decision", reviewer_model="kimi-k2")
    assert c.execute("SELECT COUNT(*) FROM audit_log WHERE"
                     " action='review_task_completed'").fetchone()[0] == 1
    for tbl in ("signal", "entry_plan", "paper_order", "ex_ante_thesis",
                "decision_validity"):
        assert c.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] == 0, tbl
