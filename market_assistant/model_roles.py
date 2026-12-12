"""模型角色绑定（规格 v5 §22.12）。

按角色而非单一模型名绑定：cheap_worker（结构化抽取/分诊）、
trader_fast（主 Trader 常规审议）、reviewer_strong（重大冲突/复盘）。
模型名一律环境变量注入，未核验前不得写成已接入或最佳（AGT-013）；
绑定记录落库可审计，升级创建新 binding 不覆盖历史。

环境变量：
    CHEAP_WORKER_MODEL / TRADER_FAST_MODEL / REVIEWER_STRONG_MODEL
    OPENAI_BASE_URL / OPENAI_API_KEY（同 provider 时复用）
"""

from __future__ import annotations

import os
import sqlite3
import uuid
from dataclasses import dataclass

# 角色 → 环境变量 + 职责 + 硬约束
ROLES = {
    "cheap_worker": {
        "env": "CHEAP_WORKER_MODEL",
        "purpose": "structured_extraction_and_triage",
        "major_conflict_adjudication": False,
        "direct_order_write": False,
    },
    "trader_fast": {
        "env": "TRADER_FAST_MODEL",
        "purpose": "material_change_and_periodic_review",
        "direct_order_write": False,
    },
    "reviewer_strong": {
        "env": "REVIEWER_STRONG_MODEL",
        "purpose": "major_conflict_flip_and_postmarket_review",
        "rule_or_order_write": False,
    },
}
LEGACY_CHEAP_ENV = "CHEAP_MODEL"      # 兼容旧配置


class RoleBindingError(ValueError):
    """角色绑定非法（无环境变量/角色不存在）。"""


@dataclass
class RoleBinding:
    role: str
    model_env: str
    model_name: str
    binding_id: str


def bind_roles(conn: sqlite3.Connection,
               require_all: bool = False) -> dict[str, RoleBinding]:
    """从环境变量解析三角色并落库绑定记录。

    require_all=True 时缺任一角色抛错（生产启动用）；False 时缺失角色
    跳过（测试/渐进部署）。同名重复绑定幂等（binding 按 model_name 去重）。
    """
    out: dict[str, RoleBinding] = {}
    missing = []
    for role, meta in ROLES.items():
        name = os.environ.get(meta["env"]) or os.environ.get(LEGACY_CHEAP_ENV)
        if not name:
            missing.append(role)
            continue
        row = conn.execute(
            "SELECT binding_id FROM model_role_binding WHERE role=? AND"
            " model_name=? AND revoked_at IS NULL", (role, name)).fetchone()
        if row is None:
            bid = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO model_role_binding(binding_id, role, model_env,"
                " model_name, bound_at) VALUES (?,?,?,?,?)",
                (bid, role, meta["env"], name, _now()))
            conn.commit()
        else:
            bid = row["binding_id"]
        out[role] = RoleBinding(role=role, model_env=meta["env"],
                                model_name=name, binding_id=bid)
    if require_all and missing:
        raise RoleBindingError(f"角色未绑定环境变量: {missing}"
                               f"（设置 {[(ROLES[r]['env']) for r in missing]}）")
    return out


def resolve(conn: sqlite3.Connection, role: str) -> str | None:
    """取角色当前生效模型名（最新未撤销绑定）。"""
    if role not in ROLES:
        raise RoleBindingError(f"未知角色: {role}")
    row = conn.execute(
        "SELECT model_name FROM model_role_binding WHERE role=? AND"
        " revoked_at IS NULL ORDER BY bound_at DESC LIMIT 1",
        (role,)).fetchone()
    if row:
        return row["model_name"]
    return (os.environ.get(ROLES[role]["env"])
            or os.environ.get(LEGACY_CHEAP_ENV))


def _now() -> str:
    from .db import utcnow
    return utcnow()
