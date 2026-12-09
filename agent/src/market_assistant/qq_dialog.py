"""QQ 交互 v141：LLM 路由 + 确定性校验（用户设计）。

路由 JSON：{type, answer, record?, update?}
  type ∈ strategy|scenario|record|update|chat
  防线：消息时间入 prompt（防时间幻觉）＋未提字段必须 null（防编造）
        ＋系统端校验/归一（不信任 LLM 数字）＋校验失败降级正则旧路。
  update：定位该用户最近一条 real_trade_report，展示前后值，审计留痕。"""
import re
import sqlite3
import uuid
from datetime import datetime, timezone

from .db import audit
from .trader_ask import ask as _ask

_TRADE_RE = re.compile(
    r"^(买入|卖出)\s+([0-9]{6})\s+(\d+)\s*股?\s*(?:([0-9.]+)\s*元?)?"
    r"(?:\s*(\d{2}:\d{2}(?::\d{2})?))?\s*(?:手续费\s*([0-9.]+)\s*元?)?$")

ROUTER_SCHEMA = {
    "type": "object",
    "required": ["type", "answer"],
    "properties": {
        "type": {"type": "string"},     # strategy|scenario|record|update|chat
        "answer": {"type": "string"},   # 给用户的回复（含记账复述/反问）
        "record": {"type": "object", "properties": {
            "symbol": {"type": "string"}, "side": {"type": "string"},
            "quantity": {"type": "integer"}, "price": {"type": "string"},
            "executed_at": {"type": "string"}, "fee": {"type": "string"}}},
        "update": {"type": "object", "properties": {
            "ref": {"type": "string"},
            "fields": {"type": "object", "properties": {
                "price": {"type": "string"}, "quantity": {"type": "integer"},
                "executed_at": {"type": "string"}, "symbol": {"type": "string"},
                "side": {"type": "string"}}}}},
    },
}


def _norm_symbol(code6: str, conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT symbol FROM instrument WHERE code6=?", (code6,)).fetchone()
    if row:
        return row["symbol"]
    return code6 + (".SH" if code6[0] == "6" else ".SZ")


def _route(conn, analyzer, text, msg_time, recent_ctx):
    prompt = (
        "你是 QQ 交易助手的路由器。当前时间：" + msg_time + "\n"
        + ("用户最近上报：" + recent_ctx + "\n" if recent_ctx else "")
        + "用户消息：\"" + text[:300] + "\"\n"
        "输出 JSON：{type, answer, record?, update?}。type 取值：strategy（问策略/规则）、"
        "scenario（问走势剧本）、record（记账）、update（修改最近一笔记账）、chat（其他讨论）。"
        "纪律：①没提到的字段一律 null，绝对禁止编造时间与价格；②record 的 executed_at 缺省时"
        "用当前时间，不要造具体分钟；③record 缺 symbol/side/quantity 任一 → type 改 chat 并在 "
        "answer 里反问缺什么；④answer 是发给用户的自然语言，记账类要包含复述。"
        "update 的 fields 只放用户明确要改的键；若用户提到某笔的编号（qq- 开头）或"
        "\"第几笔\"，把编号放进 update.ref，否则 ref 留空表示最近一条。")
    try:
        r = analyzer.analyze("qq_route", prompt, ROUTER_SCHEMA)
    except Exception:
        return None
    if not getattr(r, "ok", False):
        return None
    return r.structured or None


def _apply_record(conn, rec, msg_time, reply, raw_text):
    code6 = (rec.get("symbol") or "").strip()
    # v150：名称模糊匹配（"科创半导体etf华夏"→instrument 里查代码）
    if not re.fullmatch(r"[0-9]{6}", code6):
        row = conn.execute(
            "SELECT code6 FROM instrument WHERE name LIKE ? LIMIT 1",
            (f"%{code6[:8]}%",)).fetchone()
        if row:
            code6 = row["code6"]
    side = (rec.get("side") or "").strip().lower()
    qty = rec.get("quantity")
    if not (re.fullmatch(r"[0-9]{6}", code6) and side in ("buy", "sell")
            and isinstance(qty, int) and qty > 0):
        return False
    price = str(rec.get("price") or "").strip()
    if price and not re.fullmatch(r"[0-9]+(\.[0-9]+)?", price):
        return False
    fee = str(rec.get("fee") or "").strip()
    ex = (rec.get("executed_at") or "").strip() or msg_time
    cols = [r[1] for r in conn.execute("PRAGMA table_info(real_trade_report)")]
    if "client_report_id" not in cols:
        return False
    ref = "qq-" + uuid.uuid4().hex[:10]
    conn.execute(
        "INSERT OR IGNORE INTO real_trade_report"
        "(real_trade_id, client_report_id, account_id, symbol, side, quantity,"
        " price, executed_at, fee, status, note, reported_at, confirmed_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,'pending_confirmation',?,?,NULL)",
        ("rt_" + uuid.uuid4().hex[:10], ref, None, _norm_symbol(code6, conn),
         side, qty, price or None, ex, fee or None,
         "QQ 上报：" + raw_text[:120], datetime.now(timezone.utc).isoformat()))
    conn.commit()
    audit(conn, "qq_trade_report", actor="qq_dialog",
          detail={"ref": ref, "via": "llm_route", "text": raw_text[:120]})
    side_cn = "买入" if side == "buy" else "卖出"
    price_txt = (" @" + price) if price else ""
    reply("报单已收（待确认）",
          "复述：" + side_cn + " " + _norm_symbol(code6, conn) + " " + str(qty)
          + "股" + price_txt + "，时间 " + ex + "。\n确认请回复：确认 " + ref)
    return True


def _apply_update(conn, upd, reply):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(real_trade_report)")]
    if "client_report_id" not in cols:
        return False
    ref = (upd or {}).get("ref") or ""
    if ref:
        row = conn.execute(
            "SELECT * FROM real_trade_report WHERE client_report_id=?",
            (ref,)).fetchone()
        if not row:
            reply("修改", "找不到编号 " + str(ref) + " 的上报（编号在报单复述里）。")
            return True
    else:
        row = conn.execute(
            "SELECT * FROM real_trade_report ORDER BY reported_at DESC LIMIT 1").fetchone()
        if not row:
            reply("修改", "还没有可修改的上报记录。")
            return True
    fields = (upd or {}).get("fields") or {}
    mapping = {"price": "price", "quantity": "quantity",
               "executed_at": "executed_at", "symbol": "symbol", "side": "side"}
    sets, changes = [], []
    for k, col in mapping.items():
        if k in fields and fields[k] not in (None, ""):
            new = str(fields[k])
            old = str(row[col]) if col in row.keys() else ""
            if new != old:
                sets.append((col, new))
                changes.append(f"{col}: {old} → {new}")
    if not sets:
        reply("修改", "没有检测到有效改动（字段值与上一条相同）。")
        return True
    sql = "UPDATE real_trade_report SET " + ", ".join(f"{c}=?" for c, _ in sets) \
        + " WHERE real_trade_id=?"
    conn.execute(sql, [v for _, v in sets] + [row["real_trade_id"]])
    conn.commit()
    audit(conn, "qq_update_report", actor="qq_dialog",
          detail={"ref": row["client_report_id"], "changes": "；".join(changes)})
    reply("已修改", "上一条上报（" + str(row["client_report_id"]) + "）：\n"
          + "\n".join(changes))
    return True


def handle_message(conn, text, reply, analyzer=None, actor="qq",
                   msg_time=None):
    """v141 主入口。msg_time=消息自带时间（防幻觉锚点）。"""
    text = text.strip()
    if not text:
        return "empty"
    msg_time = msg_time or datetime.now(timezone.utc).astimezone().isoformat()[:16]
    # 确认口令走确定性路径（不给 LLM）
    m = re.match(r"^确认\s+(\S+)$", text)
    if m:
        ref = m.group(1)
        cur = conn.execute(
            "UPDATE real_trade_report SET status='confirmed'"
            " WHERE client_report_id=? AND status='pending_confirmation'", (ref,))
        conn.commit()
        ok = cur.rowcount > 0
        reply("成交确认", ref + (" 已确认入账。" if ok else " 不在待确认状态。"))
        audit(conn, "qq_confirm_fill", actor="qq_dialog", detail={"ref": ref, "ok": ok})
        return "confirm"
    # v150：本金设置（确定性）——"本金 100000" / "设置本金 100000"
    m_p = re.match(r"^(?:设置本金|本金改为|本金)\s*(\d{4,7})\s*元?$", text)
    if m_p:
        from . import real_account as _ra
        try:
            p = _ra.set_principal(conn, m_p.group(1), actor=actor)
            reply("本金设置", f"真实账户本金已设为 ¥{p}，现金与收益口径即刻生效。")
        except ValueError as exc:
            reply("本金设置", str(exc))
        return "principal"
    # LLM 路由（小模型不稳时的兜底链：schema 校验 → 确定性校验 → 正则旧路 → 反问）
    routed = _route(conn, analyzer, text, msg_time, "") if analyzer is not None else None
    if routed:
        t = routed.get("type")
        ans = str(routed.get("answer") or "").strip()
        if t == "record":
            if _apply_record(conn, routed.get("record") or {}, msg_time, reply, text):
                return "report"
            # v151：校验失败绝不回 LLM 的 answer（它可能谎称"已记录"）——
            # 用系统自己的反问，并如实说明未入库
            reply("Trader", "这笔我还没能入库——" + (ans[:200] if ans else "")
                  + "\n（入库需要：6 位代码或我认识的名称 + 买入/卖出 + 股数）")
            return "chat"
        elif t == "update":
            if _apply_update(conn, routed.get("update") or {}, reply):
                return "update"
            if ans:
                reply("Trader", ans[:800])
                return "chat"
        elif t in ("strategy", "scenario"):
            # v151：走势/策略问题走 trader_ask 真剧本（三情形+环境行），
            # 不信路由 answer 的车轱辘话
            out2 = _ask(conn, analyzer, text[:400])
            a2 = (out2.get("answer") or ans or "")[:900]
            if a2:
                reply("Trader", a2)
                return "chat"
        elif ans:
            reply("Trader", ans[:800])
            return "chat"
    # 降级：正则旧路
    mm = _TRADE_RE.match(text)
    if mm:
        side_cn, code6, qty, price, hm, fee = mm.groups()
        day = msg_time[:10]
        ex = (day + "T" + hm + ":00+08:00") if hm else msg_time
        ok = _apply_record(conn, {"symbol": code6,
                                  "side": "buy" if side_cn == "买入" else "sell",
                                  "quantity": int(qty), "price": price or "",
                                  "executed_at": ex, "fee": fee or ""},
                           msg_time, reply, text)
        if ok:
            return "report"
    reply("Trader", "没太理解——记账直接说：买入 600176 100股 10.2元；"
                    "问走势：巨石接下来怎么走；改上一条：价格改成 10.5")
    return "fallback"
