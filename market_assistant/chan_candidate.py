"""缠论候选点 schema（投顾三层融合 v0.2 §3.1）——拆栏合同的校验器。

- struct_annotation：LLM 纯标签（type/level/背驰状态/struct_grade/
  failure_modes/xiaozhuanda/provisional/evidence），**不得含数字价位**
- levels：确定性模块产出（ZG/ZD/entry_ref/invalidation + config_hash），
  levels_source 必须 = "deterministic"
- 校验职责：① LLM 栏混入数字 → 拒；② grades/枚举白名单；③ 缺
  failure_modes/provisional 标记 → 拒（宽进不等于裸奔）；④ provisional
  候选不得带 levels（未完成结构不出价位——防 repaint 的交易端表达）
"""

from __future__ import annotations

import re

CANDIDATE_TYPES = ("一买", "二买", "三买", "盘背", "中枢下沿")
LEVELS = ("30分", "日线", "周线")
GRADES = ("A", "B", "C")
DIVERGENCE_STATES = ("柱面积背驰", "黄白线背驰", "无背驰")
TREND_STRUCTURES = ("两中枢趋势", "单中枢", "盘整")
FAILURE_MODE_IDS = tuple(f"误判#{i}" for i in range(1, 7))
NUM_RE = re.compile(r"\d+\.?\d*")


class CandidateSchemaError(ValueError):
    pass


def validate_candidate(cand: dict) -> dict:
    """校验并返回归一化候选。任何违反即 CandidateSchemaError。"""
    ann = cand.get("struct_annotation")
    if not isinstance(ann, dict):
        raise CandidateSchemaError("struct_annotation 必填（LLM 纯标签栏）")
    levels = cand.get("levels")
    if not isinstance(levels, dict):
        raise CandidateSchemaError("levels 必填（确定性栏）")

    for f in ("symbol", "date"):
        if not cand.get(f):
            raise CandidateSchemaError(f"{f} 必填")
    if ann.get("type") not in CANDIDATE_TYPES:
        raise CandidateSchemaError(f"type ∈ {CANDIDATE_TYPES}")
    if ann.get("level") not in LEVELS:
        raise CandidateSchemaError(f"level ∈ {LEVELS}")
    if ann.get("struct_grade") not in GRADES:
        raise CandidateSchemaError(f"struct_grade ∈ {GRADES}")
    if ann.get("divergence_state") not in DIVERGENCE_STATES:
        raise CandidateSchemaError(f"divergence_state ∈ {DIVERGENCE_STATES}")
    if ann.get("trend_structure") not in TREND_STRUCTURES:
        raise CandidateSchemaError(f"trend_structure ∈ {TREND_STRUCTURES}")
    if not isinstance(ann.get("xiaozhuanda"), bool):
        raise CandidateSchemaError("xiaozhuanda 必须布尔")
    if not isinstance(ann.get("provisional"), bool):
        raise CandidateSchemaError("provisional 必须布尔")
    fm = ann.get("failure_modes")
    if not isinstance(fm, list) or not fm:
        raise CandidateSchemaError("failure_modes 至少一条（强制打标）")
    for m in fm:
        if m not in FAILURE_MODE_IDS:
            raise CandidateSchemaError(f"failure_mode {m} 不在清单 {FAILURE_MODE_IDS}")
    if not ann.get("evidence", "").strip():
        raise CandidateSchemaError("evidence 必填（论据+inspired_by 标注）")

    # 数值铁律：LLM 栏不得含数字价位（小数/百分比均算）
    for k, v in ann.items():
        if isinstance(v, str) and NUM_RE.search(v):
            raise CandidateSchemaError(
                f"struct_annotation.{k} 含数字 '{v[:30]}'——"
                f"价位只能进 levels（确定性）栏")

    if levels.get("levels_source") != "deterministic":
        raise CandidateSchemaError("levels_source 必须 = 'deterministic'")
    for f in ("ZG", "ZD", "entry_ref", "invalidation"):
        v = levels.get(f)
        if not isinstance(v, (int, float)) or v <= 0:
            raise CandidateSchemaError(f"levels.{f} 必须正数")
    if not levels.get("config_hash"):
        raise CandidateSchemaError("config_hash 必填（含笔口径/合并规则/级别/窗口/版本）")

    # 未完成结构不出价位（防 repaint）
    if ann["provisional"] and not ann["xiaozhuanda"]:
        raise CandidateSchemaError("provisional 结构不得带 levels——"
                                   "最后一笔未确认前不出价位")

    return cand


def is_policy_uplift_eligible(cand: dict) -> bool:
    """小转大升档资格：仅 xiaozhuanda=true 的低点候选（v0.2 §4.3 边界）。"""
    ann = cand["struct_annotation"]
    return ann.get("xiaozhuanda") is True and ann.get("provisional") is False
