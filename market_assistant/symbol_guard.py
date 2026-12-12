"""symbol_guard.py — 名称→代码核验守卫（v205，2026-12-11）。

三次张冠李戴实案（588200/588170/159583）的根因机器：旧 _norm_symbol 对"6 位
数字不在库"瞎猜 .SH/.SZ 后缀、对名称 LIKE %前8字% LIMIT 1 静默挑第一条。本模块
是唯一严格入口：核验失败一律返回空 symbol + 原因 + 候选，调用方必须放弃记账
并审计，禁止猜测（spec §11.2：无法识别的字段进入人工确认，不得猜测）。
"""

from __future__ import annotations

import re
import sqlite3

_SUFFIX_OK = ("SH", "SZ", "BJ")


def resolve_symbol_strict(conn: sqlite3.Connection, text: str):
    """严格解析。返回 (symbol, error, candidates)；symbol 非空即成功。

    规则：
    ① 完整代码 600176.SH：instrument 中存在且完全相等才放行；
    ② 6 位数字：instrument 按 code6 命中且唯一才放行（库中无 → 拒绝，
       禁止 .SH/.SZ 瞎猜）；多条 → ambiguous_code；
    ③ 名称：name 精确等值唯一命中放行；否则模糊候选（前 8 字 LIKE，≤5 条）
       唯一才放行，多条 → ambiguous_name（禁止 LIMIT 1 静默挑）。
    """
    s = (text or "").strip().upper()
    if not s:
        return "", "empty", []
    # v206：instrument 表缺失（老库/裸测试库）时降级为明确拒绝，不抛 OperationalError
    try:
        conn.execute("SELECT 1 FROM instrument LIMIT 1").fetchone()
    except sqlite3.Error:
        return "", "instrument_unavailable", []
    m = re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)", s)
    if m:
        rows = conn.execute(
            "SELECT symbol, exchange FROM instrument WHERE code6=?",
            (m.group(1),)).fetchall()
        for r in rows:
            if str(r[0]).upper() == s:
                return s, "", []
        return "", "code_not_in_universe", [tuple(r) for r in rows]
    if re.fullmatch(r"\d{6}", s):
        rows = conn.execute(
            "SELECT symbol, name, exchange FROM instrument WHERE code6=?",
            (s,)).fetchall()
        if len(rows) == 1:
            return str(rows[0][0]), "", []
        if not rows:
            return "", "code_not_in_universe", []
        return "", "ambiguous_code", [tuple(r) for r in rows]
    rows = conn.execute(
        "SELECT symbol, name FROM instrument WHERE name=?",
        (s,)).fetchall()
    if len(rows) == 1:
        return str(rows[0][0]), "", []
    if len(rows) > 1:
        return "", "ambiguous_name", [tuple(r) for r in rows]
    like = conn.execute(
        "SELECT symbol, name FROM instrument WHERE name LIKE ? LIMIT 5",
        (f"%{s[:8]}%",)).fetchall()
    if len(like) == 1:
        return str(like[0][0]), "", []
    if not like:
        return "", "name_not_found", []
    return "", "ambiguous_name", [tuple(r) for r in like]


def audit_instrument_integrity(conn: sqlite3.Connection) -> list:
    """instrument 库容体检：返回问题列表（不自动修——错数据人工眼检后处置）。

    检查：code6 与 symbol 前缀不符 / 空名 / 名称含 ETF 但 is_etf=0 /
    同 code6 多条（跨所同名代码属正常，但列出来供人工确认）。
    """
    probs = []
    try:
        rows = conn.execute(
            "SELECT symbol, code6, name, is_etf FROM instrument").fetchall()
    except sqlite3.Error:
        return probs
    for r in rows:
        sym, code6, name, is_etf = r[0], r[1], r[2], r[3]
        if not code6 or str(sym).split(".")[0] != str(code6):
            probs.append({"kind": "code6_mismatch", "symbol": sym, "code6": code6})
        if not (name or "").strip():
            probs.append({"kind": "empty_name", "symbol": sym})
        if "ETF" in (name or "") and not is_etf:
            probs.append({"kind": "etf_flag_mismatch", "symbol": sym, "name": name})
    for r in conn.execute(
            "SELECT code6, COUNT(*) n FROM instrument"
            " GROUP BY code6 HAVING n>1").fetchall():
        probs.append({"kind": "dup_code6", "code6": r[0], "count": r[1]})
    return probs
