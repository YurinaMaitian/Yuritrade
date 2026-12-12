"""QQ 交互（v153 并轨版）：LLM 路由 + 确定性校验，账本对齐 v101 正主表 real_trade。

路由：{type, answer, record?, update?}（strategy|scenario|record|update|chat）
防线：消息时间入 prompt；未提字段 null；系统端校验；record 失败绝不回 LLM 的"已记录"。
记账：real_account.insert_trade（trade_id=ref，confirmed_at 留空）→ "确认 <ref>" 填 confirmed_at。
本金："本金 5000元"（容忍元后缀）。白名单：QQ_WHITELIST_OPENIDS。"""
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
        "type": {"type": "string"},
        "answer": {"type": "string"},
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


def _norm_symbol(code_or_name: str, conn: sqlite3.Connection) -> str:
    """v205 核验守卫版：解析失败返回 ""（调用方已有 reject+审计通路）。
    旧版对库外 6 位数字瞎猜 .SH/.SZ、对名称 LIMIT 1 静默挑——588200/588170/
    159583 三次张冠李戴实案，禁止猜测（spec §11.2）。"""
    from .symbol_guard import resolve_symbol_strict
    sym, err, cands = resolve_symbol_strict(conn, code_or_name)
    if sym:
        return sym
    audit(conn, "qq_symbol_rejected", actor="qq_dialog",
          detail={"input": (code_or_name or "")[:40], "reason": err,
                  "candidates": [list(c) for c in cands[:5]]})
    conn.commit()
    return ""


def _route(conn, analyzer, text, msg_time, recent_ctx):    # v177 探针：入口审计——has_analyzer/text 一眼分辨"没到 route"还是"到了"
    audit(conn, "qq_route_entered", actor="qq_dialog",
          detail={"has_analyzer": analyzer is not None, "text": (text or "")[:80]})

    prompt = (
        "你是 QQ 交易助手的路由器。当前时间：" + msg_time + "\n"
        + ("用户最近上报：" + recent_ctx + "\n" if recent_ctx else "")
        + "用户消息：\"" + text[:300] + "\"\n"
        "输出 JSON：{type, answer, record?, update?}。type 取值：strategy（问策略/规则）、"
        "scenario（问走势剧本）、record（记账）、update（修改最近一笔记账）、chat（其他讨论）。"
        "纪律：①没提到的字段一律 null，绝对禁止编造时间与价格；②record 的 executed_at 缺省时"
        "用当前时间；③record 缺 symbol/side/quantity 任一 → type 改 chat 并在 answer 里反问；"
        "④answer 是发给用户的自然语言，不要自称已记录/已设置（系统会做）；"
        "⑤update 的 fields 只放用户明确要改的键。")
    # v174 根修：整条解析链进 try——此前 try 只包 analyze 一行，r.structured
    # 解析脏输出（免费 preview 常见）抛异常在覆盖范围外，炸穿 handle_message；
    # QQ 回调先回 200 再异步处理 → 异常被吞，连兜底回复都到不了（16:41 实案：
    # 模型 547 tok stop 正常，群内零回复零日志）。路由失败=记审计+返回 None 走兜底话术
    try:
        r = analyzer.analyze("qq_route", prompt, ROUTER_SCHEMA)
        # v177 探针：analyze 返回解剖——ok/structured 类型/有无 error，断点定位用
        audit(conn, "qq_route_analyzed", actor="qq_dialog",
              detail={"ok": bool(getattr(r, "ok", False)),
                      "structured": str(getattr(r, "structured", None))[:80],
                      "error": str(getattr(r, "error", "") or "")[:100]})
        if not getattr(r, "ok", False):
            # v176：模型软失败（429 限流/超时等，不产生 token 也无异常）此前静默——
            # 18:05 实案：免费 preview 限流 → 零 token 零审计，只能靠推理发现
            audit(conn, "qq_route_model_rejected", actor="qq_dialog",
                  detail={"model_env": getattr(analyzer, "model_env", "?"),
                          "error": str(getattr(r, "error", "") or "")[:150],
                          "text": text[:100]})
            return None
        return r.structured or None
    except Exception as _e:
        audit(conn, "qq_route_failed", actor="qq_dialog",
              detail={"error": repr(_e)[:200], "text": text[:120]})
        return None


def _apply_record(conn, rec, msg_time, reply, raw_text):
    from . import real_account as _ra
    # v169：LLM 路由鲁棒化——side 接受中文（买入/买/卖出/卖）、qty 接受 "2000股" 类字符串；
    # 校验失败记审计 qq_record_rejected（此前静默 return False，用户只看到"没能入库"不知哪字段错）
    side_raw = (rec.get("side") or "").strip().lower()
    side = {"买入": "buy", "买": "buy", "b": "buy",
            "卖出": "sell", "卖": "sell", "s": "sell"}.get(side_raw, side_raw)
    qty = rec.get("quantity")
    if isinstance(qty, str):
        try:
            qty = int(re.sub(r"[^0-9]", "", qty))
        except ValueError:
            qty = 0
    price = str(rec.get("price") or "").strip()
    reject = None
    if side not in ("buy", "sell"):
        reject = "side"
    elif not isinstance(qty, int) or qty <= 0:
        reject = "quantity"
    elif price and not re.fullmatch(r"[0-9]+(\.[0-9]+)?", price):
        reject = "price"
    symbol = "" if reject else _norm_symbol(rec.get("symbol") or "", conn)
    if not reject and not symbol:
        reject = "symbol_unknown"
    if reject:
        audit(conn, "qq_record_rejected", actor="qq_dialog",
              detail={"reason": reject, "side": rec.get("side"),
                      "qty": rec.get("quantity"), "symbol": rec.get("symbol"),
                      "price": rec.get("price"), "text": raw_text[:120]})
        return False
    ex = (rec.get("executed_at") or "").strip() or msg_time
    ref = "qq-" + uuid.uuid4().hex[:10]
    if not _ra.insert_trade(conn, ref, symbol, side, qty, price, ex,
                            fee=str(rec.get("fee") or ""), source="qq"):
        return False
    audit(conn, "qq_trade_report", actor="qq_dialog",
          detail={"ref": ref, "via": "llm_route", "text": raw_text[:120]})
    side_cn = "买入" if side == "buy" else "卖出"
    price_txt = (" @" + price) if price else ""
    reply("报单已收（待确认）",
          "复述：" + side_cn + " " + symbol + " " + str(qty) + "股" + price_txt
          + "，时间 " + ex + "。\n确认请回复：确认 " + ref)
    return True


def _apply_update(conn, upd, reply):
    from . import real_account as _ra2
    _ra2.ensure_trade_table(conn)
    ref = (upd or {}).get("ref") or ""
    if ref:
        row = conn.execute("SELECT * FROM real_trade WHERE trade_id=?", (ref,)).fetchone()
        if not row:
            reply("修改", "找不到编号 " + str(ref) + " 的上报（编号在报单复述里）。")
            return True
    else:
        row = conn.execute("SELECT * FROM real_trade ORDER BY created_at DESC LIMIT 1").fetchone()
        if not row:
            reply("修改", "还没有可修改的上报记录。")
            return True
    fields = (upd or {}).get("fields") or {}
    mapping = {"price": "price", "quantity": "quantity",
               "executed_at": "traded_date", "symbol": "symbol", "side": "side"}
    sets, changes = [], []
    for k, col in mapping.items():
        if k in fields and fields[k] not in (None, ""):
            new = str(fields[k])
            old = str(row[col]) if col in row.keys() else ""
            if new != old:
                sets.append((col, new))
                changes.append(f"{col}: {old} → {new}")
    if not sets:
        reply("修改", "没有检测到有效改动（字段值与目标相同）。")
        return True
    if "price" in [c for c, _ in sets] or "quantity" in [c for c, _ in sets]:
        try:
            px = float(dict(sets).get("price", row["price"]) or 0)
            qty = int(dict(sets).get("quantity", row["quantity"]) or 0)
            sets.append(("amount", str(round(px * qty, 3))))
        except (TypeError, ValueError):
            pass
    sql = "UPDATE real_trade SET " + ", ".join(f"{c}=?" for c, _ in sets) + " WHERE trade_id=?"
    conn.execute(sql, [v for _, v in sets] + [row["trade_id"]])
    conn.commit()
    audit(conn, "qq_update_report", actor="qq_dialog",
          detail={"ref": row["trade_id"], "changes": "；".join(changes)})
    reply("已修改", "上一条上报（" + str(row["trade_id"]) + "）：\n" + "\n".join(changes))
    return True


def handle_message(conn, text, reply, analyzer=None, actor="qq", msg_time=None):
    # v175 异常边界：处理链任何环节崩溃 → 审计 qq_handle_failed + 强制可见话术。
    # v174 只守住 _route 单点；16:47 实案证明 route 之后仍有沉默面（200 已 ack、后台任务
    # 吞异常、token 照烧、群零回复）。沉默从此函数物理删除。
    try:
        # v178 根修：v175 wrapper 把签名(含默认值)误当调用参数——
        # 内部永远收到 analyzer=None → LLM 路由整体旁路(17:55-18:54 实案, v177 探针钉死)。
        # 现在显式转发实参。
        return _handle_message_impl(conn, text, reply, analyzer=analyzer,
                                      actor=actor, msg_time=msg_time)
    except Exception as _e:
        audit(conn, "qq_handle_failed", actor="qq_dialog",
              detail={"error": repr(_e)[:300], "text": (text or "")[:150]})
        try:
            reply("Trader", "处理出错(已记录qq_handle_failed): " + repr(_e)[:80] + "。记账格式: 买入 600176 100股 10.2元")
        except Exception:
            pass
        return "error"

def _handle_message_impl(conn, text, reply, analyzer=None, actor="qq", msg_time=None):

        text = text.strip()
        if not text:
            return "empty"
        msg_time = msg_time or datetime.now(timezone.utc).astimezone().isoformat()[:16]
        # 确认（确定性）
        m = re.match(r"^确认\s+(\S+)$", text)
        if m:
            from . import real_account as _ra
            ref = m.group(1)
            ok = _ra.confirm_trade(conn, ref)
            reply("成交确认", ref + (" 已确认入账，持仓与现金口径已更新。"
                                   if ok else " 不在待确认状态（可能已确认或编号有误）。"))
            audit(conn, "qq_confirm_fill", actor="qq_dialog", detail={"ref": ref, "ok": ok})
            return "confirm"
        # 本金（确定性，容忍"元"后缀）
        m_p = re.match(r"^(?:设置本金|本金改为|本金)\s*(\d{4,7})\s*元?$", text)
        if m_p:
            from . import real_account as _ra
            try:
                p = _ra.set_principal(conn, m_p.group(1), actor=actor)
                reply("本金设置", "真实账户本金已设为 ¥" + p + "，现金与收益口径即刻生效。")
            except ValueError as exc:
                reply("本金设置", str(exc))
            return "principal"
        # LLM 路由
        routed = _route(conn, analyzer, text, msg_time, "") if analyzer is not None else None
        if routed:
            t = routed.get("type")
            ans = str(routed.get("answer") or "").strip()
            if t == "record":
                if _apply_record(conn, routed.get("record") or {}, msg_time, reply, text):
                    return "report"
                reply("Trader", "这笔没能入库——需要：代码/我认识的名称 + 买入/卖出 + 股数"
                                + ("；你提到：" + ans[:120] if ans else ""))
                return "chat"
            if t == "update":
                if _apply_update(conn, routed.get("update") or {}, reply):
                    return "update"
                reply("Trader", "修改没成功——带上编号（qq- 开头）再试，如：把 qq-xxx 改成 10.5")
                return "chat"
            if t in ("strategy", "scenario"):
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
        reply("Trader", "没太理解——记账：买入 600176 100股 10.2元；问走势：巨石接下来怎么走；"
                        "改上一条：价格改成 10.5；设本金：本金 5000元")
        return "fallback"
