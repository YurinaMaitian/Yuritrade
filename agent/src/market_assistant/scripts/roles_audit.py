"""三角色体检（v134）：配置+基准+生产路径状态一页看清。

用法：venv/bin/python -m agent.src.market_assistant.scripts.roles_audit [--json]
退出码：0=三角色齐配且过基准；1=有角色未配置/未过基准（附说明）。"""
import json
import os
import sqlite3
import sys
from pathlib import Path

ROLES = [
    ("cheap_worker", "CHEAP_WORKER_MODEL", "解读卡/简报/摘要/深研兜底",
     "事件结构化、解读卡、简报、议题摘要、盘前 digest"),
    ("trader_fast", "TRADER_FAST_MODEL", "Trader 审议/周期审议/问 Trader",
     "LLM 模式下的 APPROVE/VETO 与盘中剧本"),
    ("reviewer_strong", "REVIEWER_STRONG_MODEL", "重大冲突盲审/翻转审计/复盘归因",
     "未配置则 review_pending 堆积（AGT-014 只审计不冒充）"),
]


def audit_roles(db_path: str = "/home/minds/yuritrade-data/assistant.db") -> list:
    from ..model_benchmark import binding_verdict
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    out = []
    for role, env, _path, used in ROLES:
        model = os.environ.get(env) or os.environ.get(
            {"CHEAP_WORKER_MODEL": "CHEAP_MODEL", "TRADER_FAST_MODEL": "TRADER_MODEL",
             "REVIEWER_STRONG_MODEL": "REVIEWER_MODEL"}.get(env, env), "")
        row = {"role": role, "env": env, "model": model or "(未配置)",
               "verdict": None, "ok": False}
        if model:
            try:
                row["verdict"] = binding_verdict(conn, role, model)
            except sqlite3.Error:
                row["verdict"] = "no_table"
            row["ok"] = row["verdict"] == "approved"
        row["used_by"] = used
        out.append(row)
    conn.close()
    return out


def main() -> int:
    rows = audit_roles()
    if "--json" in sys.argv:
        print(json.dumps(rows, ensure_ascii=False))
    else:
        print("== 模型角色体检（v134）==")
        for r in rows:
            flag = "OK " if r["ok"] else ("!! " if not r["model"].startswith("(") else "-- ")
            print(f"{flag}{r['role']:<16} {r['env']:<22} 模型={r['model']}"
                  f"  基准={r['verdict'] or 'N/A'}")
            print(f"    用途：{r['used_by']}")
        bad = [r for r in rows if not r["ok"]]
        if bad:
            print(f"\n{len(bad)} 个角色未达标：", ", ".join(r["role"] for r in bad))
            print("动作：.env 配对应 MODEL → model_benchmark 跑基准（approved 线："
                  "JSON≥0.75 且字段错误≤0.3）→ 本脚本复查")
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
