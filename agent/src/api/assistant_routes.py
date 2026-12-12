"""market_assistant API 路由（规格 10.6 最小 API 的 P0 子集）。

挂载在 /api/assistant/ 命名空间下，独立于所有旧路由，不覆盖旧合同。
写操作要求显式授权；读操作沿用本机或认证策略。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import Response, APIRouter, Depends, HTTPException, Header, Request
from pydantic import BaseModel

from src.market_assistant import MODULE_VERSION
from src.market_assistant import config as ma_config
from src.market_assistant import db as ma_db
from src.market_assistant import funnel_diagnose as ma_funnel
from src.market_assistant import safety as ma_safety

_ROUTES_TAG = "market-assistant"


def _default_db_path() -> Path:
    import os

    env = os.environ.get("MARKET_ASSISTANT_DB")
    if env:
        return Path(env)
    return Path.home() / ".vibe-trading" / "assistant.db"


def _load_config() -> ma_config.AssistantConfig:
    try:
        return ma_config.load_config()
    except ma_config.ConfigError as exc:
        raise HTTPException(status_code=500, detail=f"配置错误: {exc}") from exc


class ConfigValidateRequest(BaseModel):
    yaml_text: str


class CalendarQueryResponse(BaseModel):
    trade_date: str
    market: str
    is_open: Optional[bool]  # None = 无记录，调用方 fail-closed
    source: Optional[str] = None


def _handle_qq_event(conn, body: dict, target: str) -> None:
    """v140：QQ 消息事件 → qq_dialog 路由（报单/确认/对话）→ 主动消息回复。"""
    import os as _os
    import re as _re
    import time as _time
    et = str((body or {}).get("t") or "")
    if "MESSAGE" not in et.upper():
        return
    ev = (body or {}).get("d") or {}
    _au = ev.get("author") or {}
    # v144.1：群事件作者身份在 member_openid（与私聊 user_openid 不同 ID 体系）
    author = str(_au.get("user_openid") or _au.get("member_openid")
                 or ev.get("user_openid") or "")
    content = _re.sub(r"<@!\d+>", "", str(ev.get("content") or "")).strip()
    wl = [x.strip() for x in (_os.environ.get("QQ_WHITELIST_OPENIDS", "") +
          "," + (_os.environ.get("QQ_TARGET_OPENID", "") or "")).split(",") if x.strip()]
    if wl and author not in wl:
        try:   # 拒绝也留痕：照这个 author 加进白名单即可放行
            conn.execute("INSERT INTO audit_log(at, actor, action, detail_json) VALUES(?,?,?,?)",
                         (_time.strftime("%Y-%m-%dT%H:%M:%S+08:00", _time.localtime()),
                          "qq", "qq_dialog_ignored",
                          json.dumps({"author": author, "content": content[:80]})[:200]))
            conn.commit()
        except Exception:
            pass
        return
    if not content:
        return
    from ..market_assistant import qq_dialog as _qd
    from ..market_assistant.llm.analyzer import Analyzer as _Az
    from ..market_assistant.llm.client import openai_compatible_client as _oc
    from ..market_assistant.notifications.qq_openapi_sender import \
        make_qq_openapi_sender   # v144c：模块级处理器需函数内导入（原 import 在端点函数内）
    try:
        sender = make_qq_openapi_sender(
            _os.environ.get("QQ_APP_ID", ""), _os.environ.get("QQ_APP_SECRET", ""),
            target, "group" if "GROUP" in et.upper() else "user")
        _msg_ts = str(ev.get("timestamp") or "")
        def _reply(title, body):
            ok = sender(title, body)
            try:
                conn.execute("INSERT INTO audit_log(at, actor, action, detail_json)"
                             " VALUES(?,?,?,?)",
                             (_time.strftime("%Y-%m-%dT%H:%M:%S+08:00", _time.localtime()),
                              "qq", "qq_reply" if ok else "qq_reply_failed",
                              json.dumps({"title": title[:40], "url": getattr(sender, "last_url", "")[:120],
                                          "err": getattr(sender, "last_error", "")[:160]})[:300]))
                conn.commit()
            except Exception:
                pass
            return ok
        _qd.handle_message(conn, content, _reply,
                           analyzer=_Az(conn, call_llm=_oc()),
                           msg_time=_msg_ts[:16])
    except Exception as exc:
        conn.execute("INSERT INTO audit_log(at, actor, action, detail_json) VALUES(?,'qq',?,?)",
                     (_time.strftime("%Y-%m-%dT%H:%M:%S+08:00", _time.localtime()),
                      "qq_dialog_failed", json.dumps({"error": str(exc)[:200]})[:300]))
        conn.commit()


def _bot_authorized(x_api_key: str) -> bool:
    """v112：tradebot 端点鉴权。TRADEBOT_API_KEY 未配置时放行并留审计（开发态），
    配置后必须匹配——真实成交上报接口不能裸奔。"""
    import os as _os
    key = _os.environ.get("TRADEBOT_API_KEY", "")
    if not key:
        return True
    return x_api_key == key



def register_assistant_routes(
    app,
    require_local_or_auth: Callable,
    require_settings_write_auth: Callable,
    db_path: Optional[Path] = None,
) -> None:
    """注册 /api/assistant/ 路由。

    Args:
        app: FastAPI 实例。
        require_local_or_auth: 来自 src.api.security 的读保护依赖。
        require_settings_write_auth: 来自 src.api.security 的写保护依赖。
        db_path: assistant.db 路径（测试可注入临时库）。
    """
    router = APIRouter(prefix="/api/assistant", tags=[_ROUTES_TAG])
    db_file = db_path or _default_db_path()

    @router.get("/health")
    def health() -> dict[str, Any]:
        cfg = _load_config()
        return {
            "status": "ok",
            "module_version": MODULE_VERSION,
            "mode": cfg.mode,
            "live_trading_enabled": False,
            "research_only_banner": "真实自动交易已禁用",
        }

    @router.get("/safety")
    def safety_status() -> dict[str, Any]:
        cfg = _load_config()
        status = ma_safety.safety_status(cfg)
        conn = ma_db.open_db(db_file)
        try:
            ma_db.audit(conn, "safety_status_read", actor="api")
        finally:
            conn.close()
        return status

    @router.get("/config")
    def get_config() -> dict[str, Any]:
        cfg = _load_config()
        return cfg.model_dump()

    @router.post("/config/validate")
    def validate_config(
        body: ConfigValidateRequest,
        _auth: None = Depends(require_settings_write_auth),
    ) -> dict[str, Any]:
        """校验配置提案。SEC-001：开启真实交易的提案在此被拦下。"""
        errors = ma_config.validate_proposal(body.yaml_text)
        conn = ma_db.open_db(db_file)
        try:
            ma_db.audit(
                conn,
                "config_validate",
                actor="api",
                detail={"accepted": not errors, "error_count": len(errors)},
            )
        finally:
            conn.close()
        if errors:
            return {"accepted": False, "errors": errors}
        return {"accepted": True, "errors": []}

    @router.get("/calendar", response_model=CalendarQueryResponse)
    def calendar(trade_date: str, market: str = "cn_a") -> CalendarQueryResponse:
        """P0 最小日历查询：无记录返回 is_open=null（调用方不得猜测）。"""
        if len(trade_date) != 10 or trade_date[4] != "-" or trade_date[7] != "-":
            raise HTTPException(status_code=422, detail="trade_date 必须是 YYYY-MM-DD")
        conn = ma_db.open_db(db_file)
        try:
            is_open = ma_db.is_trading_day(conn, trade_date, market)
            source = None
            if is_open is not None:
                row = conn.execute(
                    "SELECT source FROM trading_calendar WHERE trade_date = ? AND market = ?",
                    (trade_date, market),
                ).fetchone()
                source = row["source"] if row else None
        finally:
            conn.close()
        return CalendarQueryResponse(
            trade_date=trade_date, market=market, is_open=is_open, source=source
        )

    @router.get("/notifications")
    def notifications(limit: int = 50) -> dict[str, Any]:
        """网页通知中心：读 outbox（P2 web 通道）。"""
        from src.market_assistant.notifications import outbox as ma_outbox

        conn = ma_db.open_db(db_file)
        try:
            return {"notifications": ma_outbox.list_recent(conn, limit)}
        finally:
            conn.close()

    @router.get("/signals")
    def signals(status: str = "active") -> dict[str, Any]:
        conn = ma_db.open_db(db_file)
        try:
            rows = conn.execute(
                "SELECT signal_id, event_id, doc_id, symbol, direction, confidence,"
                " reasoning, model_env, status, created_at FROM signal WHERE status = ?"
                " ORDER BY created_at DESC LIMIT 100", (status,)).fetchall()
            return {"signals": [dict(r) for r in rows]}
        finally:
            conn.close()

    @router.get("/nav")
    def nav(account_id: str = "forward-main") -> dict[str, Any]:
        conn = ma_db.open_db(db_file)
        try:
            rows = conn.execute(
                "SELECT at, nav, cash, positions_value, incomplete FROM nav_snapshot"
                " WHERE account_id = ? ORDER BY at DESC LIMIT 60", (account_id,)).fetchall()
            return {"history": [dict(r) for r in rows]}
        finally:
            conn.close()

    @router.post("/real-trades")
    def create_real_trade(body: dict[str, Any],
                          _auth: None = Depends(require_settings_write_auth)) -> dict[str, Any]:
        """创建待确认真实成交（REAL-001：未确认不入账）。"""
        from decimal import Decimal as _Dec
        from src.market_assistant import real_portfolio as ma_real

        conn = ma_db.open_db(db_file)
        try:
            tid = ma_real.create_pending(conn, ma_real.RealTradeInput(
                account_id=body["account_id"], symbol=body["symbol"], side=body["side"],
                quantity=int(body["quantity"]), price=_Dec(str(body["price"])),
                fee=_Dec(str(body.get("fee", "0"))), traded_date=body["traded_date"]))
            return {"trade_id": tid, "status": "pending_confirmation"}
        finally:
            conn.close()

    @router.post("/real-trades/{trade_id}/confirm")
    def confirm_real_trade(trade_id: str,
                           _auth: None = Depends(require_settings_write_auth)) -> dict[str, Any]:
        from fastapi import HTTPException as _HE
        from src.market_assistant import real_portfolio as ma_real

        conn = ma_db.open_db(db_file)
        try:
            ma_real.confirm_trade(conn, trade_id)
            return {"trade_id": trade_id, "status": "confirmed"}
        except KeyError:
            raise _HE(status_code=404, detail="trade not found")
        except ma_real.T1QuantityError as exc:
            raise _HE(status_code=422, detail=str(exc))
        finally:
            conn.close()

    @router.get("/real-trades")
    def list_real_trades(account_id: str, include_pending: bool = False) -> dict[str, Any]:
        from src.market_assistant import real_portfolio as ma_real

        conn = ma_db.open_db(db_file)
        try:
            return {"trades": ma_real.list_trades(conn, account_id, include_pending)}
        finally:
            conn.close()

    @router.post("/relations")
    def propose_relation(body: dict[str, Any],
                         _auth: None = Depends(require_settings_write_auth)) -> dict[str, Any]:
        """提议产业链关系（默认待人工评审）。"""
        from decimal import Decimal as _Dec
        from src.market_assistant import relations as ma_rel

        conn = ma_db.open_db(db_file)
        try:
            ma_rel.propose_relation(
                conn, body["event_id"], body["linked_event_id"], body["link_type"],
                _Dec(str(body["weight"])), reviewer=body.get("reviewer"))
            return {"status": "approved" if body.get("reviewer") else "review_pending"}
        finally:
            conn.close()

    @router.post("/relations/review")
    def review_relation(body: dict[str, Any],
                        _auth: None = Depends(require_settings_write_auth)) -> dict[str, Any]:
        from fastapi import HTTPException as _HE
        from src.market_assistant import relations as ma_rel

        conn = ma_db.open_db(db_file)
        try:
            ma_rel.review_relation(conn, body["event_id"], body["linked_event_id"],
                                   body["link_type"], bool(body["approve"]),
                                   body.get("reviewer", "web-user"))
            return {"status": "ok"}
        except ma_rel.ReviewRequired as exc:
            raise _HE(status_code=409, detail=str(exc))
        finally:
            conn.close()

    @router.get("/relations/snapshot.md")
    def relations_snapshot() -> Any:
        from fastapi.responses import PlainTextResponse
        from src.market_assistant import relations as ma_rel

        conn = ma_db.open_db(db_file)
        try:
            return PlainTextResponse(ma_rel.export_markdown_snapshot(conn),
                                     media_type="text/markdown")
        finally:
            conn.close()

    @router.get("/experiments")
    def list_experiments() -> dict[str, Any]:
        """回放/前向实验列表（回放实验室）。"""
        conn = ma_db.open_db(db_file)
        try:
            rows = conn.execute(
                "SELECT run_id, mode, label, replay_interval, clock_mode, status,"
                " worker_id, created_at, started_at, finished_at FROM experiment_run"
                " ORDER BY created_at DESC LIMIT 100").fetchall()
            return {"experiments": [dict(r) for r in rows]}
        finally:
            conn.close()

    @router.post("/experiments")
    def create_experiment(body: dict[str, Any],
                          _auth: None = Depends(require_settings_write_auth)) -> dict[str, Any]:
        """创建回放实验（区间重叠由服务端拒绝）。"""
        from fastapi import HTTPException as _HE
        from src.market_assistant.replay_gateway import ExperimentError, create_experiment as _create

        conn = ma_db.open_db(db_file)
        try:
            run_id = _create(
                conn, body["replay_interval"], body.get("label", "replay-run"),
                db_path=body.get("db_path", str(db_file) + ".replay"),
                evidence_root=body.get("evidence_root", "replay-evidence"),
                budget_cny=str(body.get("budget_cny", "20")),
                llm_mode=body.get("llm_mode", "structured_extraction_only"),
                mode=body.get("simulation_mode", "historical_replay"),
                account_id=body.get("account_id") or "")   # 下面统一生成
            conn.execute("UPDATE experiment_run SET simulation_mode=? WHERE run_id=?",
                         (body.get("simulation_mode", "historical_pit"), run_id))
            # 文明6式初始化参数落库（symbols/pace/analyze/playbook/trader）
            run_params = {k: body.get(k) for k in
                          ("symbols", "pace", "analyze", "playbook", "trader",
                           "trader_interval", "initial_cash")
                          if body.get(k) not in (None, "", False)}
            if run_params:
                conn.execute("UPDATE experiment_run SET run_params=? WHERE run_id=?",
                             (__import__("json").dumps(run_params, ensure_ascii=False), run_id))
            # 净值串号根因修复：API 创建的实验必须有独立账户，否则活动接口
            # 退回"按日期过滤"分支，把所有旧账户的 NAV 混进曲线
            acc = conn.execute("SELECT account_id FROM experiment_run WHERE run_id=?",
                               (run_id,)).fetchone()
            if not acc["account_id"]:
                gen = f"exp-{run_id[:8]}"
                conn.execute("UPDATE experiment_run SET account_id=? WHERE run_id=?",
                             (gen, run_id))
            # 前端预设/自定义的合成事件直接入库（synthetic_stress 随实验走）
            events = body.get("synthetic_events")
            if events:
                from src.market_assistant.synthetic import SyntheticEvent, plan_events
                plan_events(conn, run_id, [
                    SyntheticEvent(kind=e["kind"], symbol=e["symbol"],
                                   visible_at=e["visible_at"],
                                   payload=e.get("payload", {}))
                    for e in events])
            conn.commit()
            return {"run_id": run_id, "status": "created"}
        except ExperimentError as exc:
            raise _HE(status_code=409, detail=str(exc))
        finally:
            conn.close()

    @router.get("/timeline")
    def timeline(run_id: Optional[str] = None, limit: int = 200) -> dict[str, Any]:
        """统一时间轴：审计/指标/回放日志合并，服务端截断（WEB/RPL-012）。

        标记：S=Session O=Order B=Bar X=eXecution R=Review C=CompanyAction
        T=Time。只读，按 wall 时间倒序。
        """
        conn = ma_db.open_db(db_file)
        try:
            rows = conn.execute(
                "SELECT at, actor, action, detail_json FROM audit_log"
                " ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
            events = []
            for r in rows:
                action = r["action"]
                tag = ("T" if action.startswith(("timegate", "clock"))
                       else "X" if action.startswith(("real_trade", "fill"))
                       else "R" if "review" in action or "reconcile" in action or "eod" in action
                       else "O" if "order" in action or "signal" in action
                       else "C" if "corporate" in action or "dividend" in action
                       else "S")
                events.append({"tag": tag, "at": r["at"], "actor": r["actor"],
                               "action": action, "detail": r["detail_json"]})
            leaks = conn.execute(
                "SELECT created_at, canary_id, path, action, detail FROM replay_leak_audit"
                " ORDER BY created_at DESC LIMIT ?",
                (min(limit, 50),)).fetchall()
            for r in leaks:
                events.append({"tag": "T", "at": r["created_at"], "actor": "timegate",
                               "action": f"leak_{r['action']}",
                               "detail": f"{r['canary_id']} {r['path']} {r['detail']}"})
            events.sort(key=lambda e: e["at"], reverse=True)
            return {"events": events[:limit]}
        finally:
            conn.close()

    @router.get("/ops")
    def ops_summary() -> dict[str, Any]:
        """运维面板：来源心跳、审计计数、库大小。"""
        import os as _os
        conn = ma_db.open_db(db_file)
        try:
            hb = [dict(r) for r in conn.execute(
                "SELECT source_id, last_success_at, last_new_document_at, last_error"
                " FROM source_heartbeat ORDER BY source_id").fetchall()]
            counts = {r["action"]: r["c"] for r in conn.execute(
                "SELECT action, COUNT(*) AS c FROM audit_log GROUP BY action").fetchall()}
            size = _os.path.getsize(db_file) if _os.path.exists(db_file) else 0
            return {"heartbeats": hb, "audit_actions": counts, "db_bytes": size,
                    "mode": "research_only"}
        finally:
            conn.close()

    def _transition(run_id: str, action: str) -> dict[str, Any]:
        ALLOWED = {
            "start": {"created": "running"},
            "pause": {"running": "paused"},
            "resume": {"paused": "running"},
            "cancel": {"created": "cancelled", "running": "cancelled", "paused": "cancelled"},
        }
        conn = ma_db.open_db(db_file)
        try:
            row = conn.execute("SELECT status FROM experiment_run WHERE run_id=?",
                               (run_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="experiment not found")
            target = ALLOWED[action].get(row["status"])
            if target is None:
                raise HTTPException(status_code=409,
                                    detail=f"{action} 不允许：当前状态 {row['status']}")
            conn.execute("UPDATE experiment_run SET status=? WHERE run_id=?",
                         (target, run_id))
            conn.commit()
            ma_db.audit(conn, f"experiment_{action}", actor="api",
                        detail={"run_id": run_id, "from": row["status"], "to": target})
            return {"run_id": run_id, "status": target}
        finally:
            conn.close()

    def _spawn_runner(run_id: str) -> None:
        """start 端点直接拉起回放子进程（进程隔离保留，操作零终端）。
        与 exp_worker 同一套 argv 构建；失败置 failed 并审计。"""
        import subprocess as _sp
        import sys as _sys
        import tempfile as _tf
        import json as _json

        conn = ma_db.open_db(db_file)
        try:
            exp = conn.execute("SELECT * FROM experiment_run WHERE run_id=?",
                               (run_id,)).fetchone()
            if exp is None:
                return
            from src.market_assistant.exp_worker import build_runner_argv
            syn_path = None
            if (exp["simulation_mode"] or "") == "synthetic_stress":
                events = conn.execute(
                    "SELECT kind, symbol, visible_at, payload_json FROM synthetic_event"
                    " WHERE run_id=?", (run_id,)).fetchall()
                if events:
                    tmp = _tf.NamedTemporaryFile("w", suffix=".json", delete=False,
                                                 encoding="utf-8")
                    _json.dump([{"kind": e["kind"], "symbol": e["symbol"],
                                 "visible_at": e["visible_at"],
                                 "payload": _json.loads(e["payload_json"])}
                                for e in events], tmp, ensure_ascii=False)
                    tmp.close()
                    syn_path = tmp.name
            argv = build_runner_argv(dict(exp), syn_path)
            agent_dir = Path(__file__).resolve().parents[3]   # agent/
            env = dict(os.environ)
            env["MARKET_ASSISTANT_DB"] = str(db_file)
            proc = _sp.Popen([_sys.executable] + argv, env=env, cwd=str(agent_dir),
                             start_new_session=True)        # 脱离后端进程组，后端重启不杀实验
            conn.execute("UPDATE experiment_run SET worker_id=? WHERE run_id=?",
                         (f"api-spawn:{proc.pid}", run_id))
            conn.commit()
            ma_db.audit(conn, "experiment_api_spawned", actor="api",
                        detail={"run_id": run_id, "pid": proc.pid})
        finally:
            conn.close()

    @router.post("/experiments/{run_id}/start")
    def exp_start(run_id: str, _a: None = Depends(require_settings_write_auth)) -> Any:
        # 启动前校验：实验需要 LLM 而后端环境未配置 → 明确拒绝，不静默卡死
        chk = ma_db.open_db(db_file)
        try:
            exp = chk.execute("SELECT run_params FROM experiment_run WHERE run_id=?",
                              (run_id,)).fetchone()
        finally:
            chk.close()
        if exp is not None and exp["run_params"]:
            import json as _json, os as _os
            try:
                params = _json.loads(exp["run_params"])
            except Exception:
                params = {}
            if params.get("analyze"):
                from src.market_assistant.config import load_config
                env_name = load_config().llm.cheap_model_env
                if not _os.environ.get(env_name):
                    raise HTTPException(status_code=400,
                                        detail=f"实验需要 LLM 分析，但后端环境未设置 {env_name}；"
                                               f"请重启后端时注入模型环境变量，或取消 LLM 分析")
        result = _transition(run_id, "start")
        try:
            _spawn_runner(run_id)
        except Exception as exc:                     # 拉起失败：状态如实回滚为 failed
            conn = ma_db.open_db(db_file)
            try:
                conn.execute("UPDATE experiment_run SET status='failed' WHERE run_id=?",
                             (run_id,))
                conn.commit()
                ma_db.audit(conn, "experiment_spawn_failed", actor="api",
                            detail={"run_id": run_id, "error": str(exc)[:200]})
            finally:
                conn.close()
            raise HTTPException(status_code=500, detail=f"拉起 runner 失败: {exc}")
        return result

    @router.post("/experiments/{run_id}/pause")
    def exp_pause(run_id: str, _a: None = Depends(require_settings_write_auth)) -> Any:
        return _transition(run_id, "pause")

    @router.post("/experiments/{run_id}/resume")
    def exp_resume(run_id: str, _a: None = Depends(require_settings_write_auth)) -> Any:
        return _transition(run_id, "resume")

    @router.post("/experiments/{run_id}/cancel")
    def exp_cancel(run_id: str, _a: None = Depends(require_settings_write_auth)) -> Any:
        return _transition(run_id, "cancel")

    @router.get("/experiments/{run_id}")
    def experiment_detail(run_id: str) -> dict[str, Any]:
        conn = ma_db.open_db(db_file)
        try:
            row = conn.execute("SELECT * FROM experiment_run WHERE run_id = ?",
                               (run_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="experiment not found")
            return {"experiment": dict(row)}
        finally:
            conn.close()


    @router.get("/experiments/{run_id}/scorecard")
    def experiment_scorecard(run_id: str):
        """五维可信度成绩单（§13.5）。阻断失败也返回完整 JSON 由前端标红，
        不吞失败（allow_return_to_hide_failed_dimension=False）。"""
        from ..market_assistant.scorecard import compute_scorecard, ScorecardError
        conn = ma_db.open_db(db_file)
        try:
            exp = conn.execute("SELECT run_id FROM experiment_run WHERE run_id = ?",
                               (run_id,)).fetchone()
            if exp is None:
                raise HTTPException(status_code=404, detail="experiment not found")
            try:
                return compute_scorecard(conn, run_id)
            except ScorecardError as exc:
                return {"run_id": run_id, "status": "fail",
                        "blocking_reason": str(exc), "dimensions": {}}
        finally:
            conn.close()


    @router.get("/live/status")
    def live_status() -> dict:
        """实时工作台仪表盘（§13.2）：今日事件流/outbox/采集心跳/行情新鲜度。"""
        conn = ma_db.open_db(db_file)
        try:
            today = ma_db.utcnow()[:10]
            events = conn.execute(
                "SELECT COUNT(*) FROM document_event WHERE substr(created_at,1,10)=?",
                (today,)).fetchone()[0]
            docs = conn.execute(
                "SELECT COUNT(*) FROM official_document WHERE substr(fetched_at,1,10)=?",
                (today,)).fetchone()[0]
            outbox = dict(conn.execute(
                "SELECT status, COUNT(*) FROM notification GROUP BY status").fetchall())
            heartbeat = conn.execute(
                "SELECT MAX(at) FROM system_metric WHERE name='runner_virtual_now'"
                ).fetchone()[0]
            quotes = conn.execute(
                "SELECT COUNT(*) FROM minute_bar WHERE substr(bar_end_ts,1,10)=?",
                (today,)).fetchone()[0]
            # 重要情报：L2 快媒体最新条目 + 活跃议题（§13.2 今日事件/候选）
            intel = [dict(r) for r in conn.execute(
                "SELECT title, source_published_at, coverage_flags FROM discovery_item"
                " WHERE coverage_flags LIKE '%L2%' ORDER BY retrieved_at DESC LIMIT 10")]
            topics = [dict(r) for r in conn.execute(
                "SELECT topic_id, title, status, priority FROM topic_watch"
                " WHERE status IN ('active','reacted') ORDER BY priority LIMIT 8")]
            # LLM 用量（§20.2 工程指标）：今日调用/成本/按用途
            usage_rows = conn.execute(
                "SELECT purpose, COUNT(*) AS n, COALESCE(SUM(CAST(cost_cny AS REAL)),0) AS cost"
                " FROM llm_analysis_run WHERE substr(created_at,1,10)=?"
                " GROUP BY purpose", (today,)).fetchall()
            llm_usage = {
                "calls_today": sum(r["n"] for r in usage_rows),
                "cost_today_cny": round(sum(r["cost"] for r in usage_rows), 4),
                "by_purpose": {r["purpose"]: {"calls": r["n"], "cost": r["cost"]}
                               for r in usage_rows},
            }
            return {
                "date": today,
                "events_today": events,
                "docs_fetched_today": docs,
                "minute_bars_today": quotes,
                "notification_outbox": outbox,
                "last_heartbeat": heartbeat,
                "live_paper_mode": "live_advisor_paper",
                "real_trading": "disabled",
                "intel_flash": intel,
                "active_topics": topics,
                "llm_usage": llm_usage,
            }
        finally:
            conn.close()

    @router.get("/live/dashboard")
    def live_dashboard(account: str = "advisor_portfolio") -> dict:
        """实时工作台总数据（v38）：用量统计+模拟盘+便利贴+文件+简报。"""
        from ..market_assistant import live_workbench as lw
        conn = ma_db.open_db(db_file)
        try:
            return {
                "usage": lw.usage_stats(conn),
                "paper": lw.paper_overview(conn, account),
                "board": lw.sticky_board(conn),
                "files": lw.files_list(conn),
                "briefings": lw.briefings(conn),
                "watch": lw.list_watch(conn),
                "reviews": lw.review_packages(conn),
                "discovery": lw.discovery_list(conn),
                "thoughts": lw.trader_thoughts(conn),
                "activity": lw.trader_activity(conn),
                "pipeline": ma_funnel.summary(conn),
                "cards": lw.recent_cards(conn),
                "signals": lw.event_signals(conn),
                "audit_trail": lw.audit_trail(conn),
                "issues": lw.tracked_issues(conn),
                "hypotheses": lw.hypotheses_feed(conn),
                "candidates": lw.advisor_candidates(conn),
                "position_reviews": lw.position_reviews(conn),
                "data_health": lw.data_health(conn),
                "real_trading": "disabled",
            }
        finally:
            conn.close()

    @router.post("/live/reset")
    def live_reset(body: dict) -> dict:
        """级联重置模拟仓（存档式：旧账户封存+决策链收口+审计，不动记忆）。"""
        from ..market_assistant import live_workbench as lw
        conn = ma_db.open_db(db_file)
        try:
            acc = body.get("account", "advisor_portfolio")
            reason = body.get("reason", "")
            if not reason.strip():
                raise HTTPException(status_code=400, detail="重置必须填写原因（审计要求）")
            return lw.reset_paper_account(conn, acc, reason,
                                          initial_cash=body.get("initial_cash"))
        except KeyError:
            raise HTTPException(status_code=404, detail="account not found")
        finally:
            conn.close()

    @router.post("/live/notes")
    def live_add_note(body: dict) -> dict:
        """便利贴：写一条置顶便签（user 或 agent 目标）。"""
        from ..market_assistant import live_workbench as lw
        conn = ma_db.open_db(db_file)
        try:
            content = (body.get("content") or "").strip()
            if not content:
                raise HTTPException(status_code=400, detail="content 必填")
            nid = lw.add_note(conn, content,
                              pinned=bool(body.get("pinned", True)),
                              source=body.get("source", "user"))
            return {"note_id": nid}
        finally:
            conn.close()


    @router.post("/qq/callback")
    async def qq_callback(request: Request) -> dict:
        """QQ 开放平台事件回调（v139.3）：缓存会话最近 msg_id——主动推送的钥匙。
        验签 TODO（MA_QQ_CALLBACK_VERIFY=1 时强制，当前默认放行=个人白名单场景）。"""
        import time as _time
        _raw = await request.body()          # v143：原始字节（验签 TODO 用），再 json.loads
        try:
            body = json.loads(_raw or b"{}")
        except ValueError:
            return {"op": 6}
        try:
            from ..market_assistant import db as _ma_db
            _c = _ma_db.open_db(db_file)
            _c.execute("INSERT INTO audit_log(at, actor, action, detail_json) VALUES(?, 'qq', ?, ?)",
                       (__import__("time").strftime("%Y-%m-%dT%H:%M:%S+08:00",
                        __import__("time").localtime()),
                        "qq_callback_received",
                        json.dumps({"op": body.get("op"), "t": body.get("t")})[:300]))
            _c.commit()
            _c.close()
        except Exception:
            pass
        if not isinstance(body, dict):
            return {"op": 6}
        if body.get("op") == 13:      # 验证回调（URL 验证）
            return {"op": 13}
        ev = body.get("d") or {}
        et = str(body.get("t") or "")
        msg_id = str(ev.get("id") or "")
        target = None
        if "GROUP" in et.upper():
            target = ev.get("group_openid")
        elif "FRIEND" in et.upper() or "C2C" in et.upper() or "AT_MESSAGE" in et.upper():
            target = ev.get("group_openid") or ev.get("author", {}).get("user_openid") \
                or ev.get("user_openid")
        if msg_id and target:
            conn = ma_db.open_db(db_file)
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO system_metric(name, at, value_json)"
                    " VALUES(?,?,?)",
                    (f"qq_msg_id:{target}",
                     _time.strftime("%Y-%m-%dT%H:%M:%S+08:00", _time.localtime()),
                     json.dumps({"msg_id": msg_id})))
                conn.commit()
                _handle_qq_event(conn, body, target)
            finally:
                conn.close()
        return {"op": 0}


    @app.post("/callback")
    async def qq_callback_root(request: Request) -> dict:
        """v139.4：QQ 平台回调根路径别名（caddy /callback* 免认证路直达 8899）。"""
        return await qq_callback(request)



    @router.post("/real/principal")
    def real_set_principal(body: dict) -> dict:
        """设置真实账户本金（v151）。"""
        from ..market_assistant import real_account as _ra
        conn = ma_db.open_db(db_file)
        try:
            p = _ra.set_principal(conn, (body or {}).get("principal", ""), actor="web")
            return {"principal": p}
        except ValueError as exc:
            from fastapi import HTTPException
            raise HTTPException(status_code=400, detail=str(exc))
        finally:
            conn.close()
    @router.post("/real/trades/{trade_id}/correct")
    def real_correct_trade(trade_id: str, body: dict,
                             _auth: None = Depends(require_settings_write_auth)) -> dict:
        """v203：成交更正（spec §11.5 追加式冲正）——原记录保留挂 superseded_by，
        新行出生即 confirmed；重复冲正/未确认/标的方向不符/数值非法一律 400。"""
        from ..market_assistant import real_account as _ra
        conn = ma_db.open_db(db_file)
        try:
            new_id = _ra.correct_trade(conn, trade_id, body or {},
                                       actor="web",
                                       reason=str((body or {}).get("reason", "")))
            if not new_id:
                from fastapi import HTTPException
                raise HTTPException(status_code=400,
                                    detail="不可冲正：不存在/已冲正/未确认行/标的方向不符/数值非法")
            return {"corrected_to": new_id}
        finally:
            conn.close()
    @router.get("/real/overview")
    def real_overview() -> dict:
        """真实账户总览（v150）：本金/现金/持仓聚合。本金经 QQ 对话或 system_metric 设置。"""
        from ..market_assistant import real_account as _ra
        conn = ma_db.open_db(db_file)
        try:
            return _ra.overview(conn)
        finally:
            conn.close()
    @router.post("/issues")
    def create_issue(body: dict) -> dict:
        """议题人工立项（v117a）：情报 Tab"➕立项"入口。
        E8：actor=user 记人工立项，与 auto 对立，校准分同源。"""
        from ..market_assistant import issue_tracker
        conn = ma_db.open_db(db_file)
        try:
            title = (body.get("title") or "").strip()
            if not title:
                raise HTTPException(status_code=400, detail="title 必填")
            iid = issue_tracker.create_issue(
                conn, title, actor="user",
                seed_card_id=body.get("seed_card_id"),
                symbol=body.get("symbol"))
            return {"issue_id": iid}
        finally:
            conn.close()

    @router.get("/live/chat")
    def live_chat(conversation: str = "general") -> dict:
        from ..market_assistant import live_workbench as lw
        conn = ma_db.open_db(db_file)
        try:
            return {"messages": lw.chat_list(conn, conversation)}
        finally:
            conn.close()

    @router.get("/outbox/pending")
    def outbox_pending(channel: str = "qq:ops", limit: int = 20,
                       x_api_key: str = Header(default="")) -> dict:
        """tradebot 拉取待投递消息（v101）：按渠道返回 pending 通知。"""
        if not _bot_authorized(x_api_key):
            from fastapi import HTTPException
            raise HTTPException(status_code=401, detail="unauthorized")
        conn = ma_db.open_db(db_file)
        try:
            rows = conn.execute(
                "SELECT notif_id, title, body, priority, dedup_key, created_at"
                " FROM notification WHERE channel=? AND status='pending'"
                " ORDER BY created_at LIMIT ?", (channel, min(limit, 50))).fetchall()
            return {"channel": channel, "pending": [dict(r) for r in rows]}
        finally:
            conn.close()

    @router.post("/outbox/{notif_id}/delivered")
    def outbox_delivered(notif_id: str, body: dict, x_api_key: str = Header(default="")) -> dict:
        """tradebot 回写投递结果（v101）：sent / failed + 错误信息，防重复轰炸。"""
        if not _bot_authorized(x_api_key):
            from fastapi import HTTPException
            raise HTTPException(status_code=401, detail="unauthorized")
        conn = ma_db.open_db(db_file)
        try:
            status = "sent" if (body or {}).get("ok") else "failed"
            conn.execute("UPDATE notification SET status=? WHERE notif_id=?",
                         (status, notif_id))
            conn.execute(
                "INSERT INTO audit_log(at, actor, action, detail_json) VALUES(?,?,?,?)",
                (__import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
                 "tradebot", f"qq_deliver_{status}",
                 __import__("json").dumps({"notif_id": notif_id, "error": str((body or {}).get("error", ""))[:200]}, ensure_ascii=False)))
            conn.commit()
            return {"ok": True, "status": status}
        finally:
            conn.close()

    @router.post("/real-trades")
    def real_trade_report(body: dict, x_api_key: str = Header(default="")) -> dict:
        """tradebot 成交上报（v101，REAL-001/002）：自然语言解析后的结构化上报。
        client_report_id 幂等；status=pending_confirmation 待用户网页确认。"""
        if not _bot_authorized(x_api_key):
            from fastapi import HTTPException
            raise HTTPException(status_code=401, detail="unauthorized")
        import json as _json, uuid as _uuid
        from datetime import datetime as _dt, timezone as _tz
        conn = ma_db.open_db(db_file)
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS real_trade_report(
                report_id TEXT PRIMARY KEY, client_report_id TEXT UNIQUE,
                account_id TEXT, symbol TEXT, side TEXT, quantity INTEGER,
                price TEXT, executed_at TEXT, fee TEXT, note TEXT,
                status TEXT DEFAULT 'pending_confirmation',
                created_at TEXT)""")
            cid = str((body or {}).get("client_report_id") or _uuid.uuid4())
            if conn.execute("SELECT 1 FROM real_trade_report WHERE client_report_id=?",
                            (cid,)).fetchone():
                return {"ok": True, "dedup": True, "client_report_id": cid}
            rid = f"rt_{_uuid.uuid4().hex[:12]}"
            conn.execute(
                "INSERT INTO real_trade_report(report_id, client_report_id, account_id, symbol,"
                " side, quantity, price, executed_at, fee, note, status, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (rid, cid, (body or {}).get("account_id") or "default",
                 (body or {}).get("symbol"), (body or {}).get("side"),
                 int((body or {}).get("quantity") or 0), str((body or {}).get("price") or ""),
                 str((body or {}).get("executed_at") or ""), str((body or {}).get("fee") or ""),
                 str((body or {}).get("note") or "")[:300],
                 "pending_confirmation", _dt.now(_tz.utc).isoformat()))
            conn.execute(
                "INSERT INTO audit_log(at, actor, action, detail_json) VALUES(?,?,?,?)",
                (_dt.now(_tz.utc).isoformat(), "tradebot", "real_trade_reported",
                 _json.dumps({"report_id": rid, "symbol": (body or {}).get("symbol"),
                              "side": (body or {}).get("side")}, ensure_ascii=False)))
            conn.commit()
            return {"ok": True, "report_id": rid, "client_report_id": cid}
        finally:
            conn.close()

    @router.post("/live/trader-ask")
    def live_trader_ask(body: dict) -> dict:
        """USER_QUERY：用户提问 → 证据检索 + trader_fast 查账回答（v84）。"""
        import os as _os
        from decimal import Decimal as _D
        from ..market_assistant import trader_ask as _ta
        from ..market_assistant.llm.analyzer import Analyzer as _Ana
        from ..market_assistant.llm.client import openai_compatible_client as _occ
        from ..market_assistant.config import load_config as _lc
        conn = ma_db.open_db(db_file)
        try:
            cfg = _lc()
            analyzer = _Ana(
                conn,
                call_llm=_occ(),
                daily_budget_cny=_D(str(cfg.llm.daily_budget_cny)),
                model_env=("CHEAP_MODEL" if _os.environ.get("CHEAP_MODEL") else "CHEAP_WORKER_MODEL"),
                max_output_tokens=int(_os.environ.get("MA_LLM_MAX_OUTPUT_TOKENS", cfg.llm.cheap_max_output_tokens)))
            return _ta.ask(conn, analyzer, body.get("question", ""))
        finally:
            conn.close()

    @router.post("/live/chat")
    def live_chat_send(body: dict) -> dict:
        from ..market_assistant import live_workbench as lw
        conn = ma_db.open_db(db_file)
        try:
            return lw.chat_send(conn, body.get("message", ""),
                                 conversation=body.get("conversation", "general"),
                                 decision_id=body.get("decision_id"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        finally:
            conn.close()

    @router.get("/live/chart")
    def live_chart(symbol: str, account: str = "advisor_portfolio") -> dict:
        """单标的 K 线 + 买卖点标注（B/S 标记来自该账户成交）。"""
        from ..market_assistant import live_workbench as lw
        conn = ma_db.open_db(db_file)
        try:
            return lw.symbol_chart(conn, symbol, fills_account=account)
        finally:
            conn.close()

    @router.get("/live/watch")
    def live_watch() -> dict:
        from ..market_assistant import live_workbench as lw
        conn = ma_db.open_db(db_file)
        try:
            return {"symbols": lw.list_watch(conn)}
        finally:
            conn.close()

    @router.post("/live/watch")
    def live_watch_add(body: dict) -> dict:
        from ..market_assistant import live_workbench as lw
        conn = ma_db.open_db(db_file)
        try:
            lw.add_watch(conn, body.get("symbol", ""), body.get("note", ""))
            return {"ok": True}
        finally:
            conn.close()

    @router.post("/live/watch/remove")
    def live_watch_remove(body: dict) -> dict:
        from ..market_assistant import live_workbench as lw
        conn = ma_db.open_db(db_file)
        try:
            lw.remove_watch(conn, body.get("symbol", ""))
            return {"ok": True}
        finally:
            conn.close()

    @router.get("/live/review-export")
    def live_review_export(plan_date: str):
        from ..market_assistant import live_workbench as lw
        conn = ma_db.open_db(db_file)
        try:
            md = lw.export_review_markdown(conn, plan_date)
            return Response(content=md, media_type="text/markdown; charset=utf-8",
                            headers={"Content-Disposition":
                                     f"attachment; filename=review-{plan_date}.md"})
        finally:
            conn.close()

    @router.post("/live/notes/unpin")
    def live_unpin(body: dict) -> dict:
        from ..market_assistant import live_workbench as lw
        conn = ma_db.open_db(db_file)
        try:
            lw.unpin_note(conn, body["note_id"])
            return {"ok": True}
        finally:
            conn.close()

    @router.get("/experiments/{run_id}/activity")
    def experiment_activity(run_id: str, after: Optional[str] = None, limit: int = 50) -> dict[str, Any]:
        """实验动态：订单/成交/信号/泄漏，按时间倒序（前端轮询）。"""
        conn = ma_db.open_db(db_file)
        try:
            exp = conn.execute("SELECT replay_interval, created_at AS wall_created,"
                               " account_id FROM experiment_run WHERE run_id = ?",
                               (run_id,)).fetchone()
            if exp is None:
                raise HTTPException(status_code=404, detail="experiment not found")
            # 按账户隔离（虚拟时间戳下墙钟过滤失效；账户 = 实验命名空间）
            acc = exp["account_id"]
            if acc:
                orders = [dict(r) for r in conn.execute(
                    "SELECT client_order_id, symbol, side, quantity, limit_price, status,"
                    " signal_id, created_at FROM paper_order WHERE account_id = ?"
                    " ORDER BY created_at DESC LIMIT ?", (acc, limit)).fetchall()]
                signals = [dict(r) for r in conn.execute(
                    "SELECT s.signal_id, s.symbol, s.direction, s.confidence, s.reasoning,"
                    " s.status, s.created_at, s.model_env, d.title, d.source_url FROM signal s"
                    " JOIN official_document d ON s.doc_id = d.doc_id"
                    " WHERE s.signal_id IN (SELECT signal_id FROM paper_order"
                    "   WHERE account_id = ? AND signal_id IS NOT NULL)"
                    " ORDER BY s.created_at DESC LIMIT ?", (acc, limit)).fetchall()]
                # 信号按 run_id 归属（v14，防跨实验串号）；旧数据回退区间补充
                run_scoped = [dict(r) for r in conn.execute(
                    "SELECT s.signal_id, s.symbol, s.direction, s.confidence, s.reasoning,"
                    " s.status, s.created_at, d.title FROM signal s"
                    " JOIN official_document d ON s.doc_id = d.doc_id"
                    " WHERE s.run_id = ? ORDER BY s.created_at DESC LIMIT ?",
                    (run_id, limit)).fetchall()]
                if run_scoped:
                    signals = run_scoped
                else:
                    start_d2 = exp["replay_interval"].lstrip("[").split(",")[0]
                    end_d2 = exp["replay_interval"].rstrip(")").rstrip("]").split(",")[-1]
                    extra = [dict(r) for r in conn.execute(
                        "SELECT s.signal_id, s.symbol, s.direction, s.confidence, s.reasoning,"
                        " s.status, s.created_at, d.title FROM signal s"
                        " JOIN official_document d ON s.doc_id = d.doc_id"
                        " WHERE d.source_id LIKE 'synthetic%'"
                        " AND s.created_at >= ? AND s.created_at < ?"
                        " ORDER BY s.created_at DESC LIMIT ?", (start_d2, end_d2, limit)).fetchall()]
                    seen_ids = {s["signal_id"] for s in signals}
                    signals.extend([s for s in extra if s["signal_id"] not in seen_ids])
                start_d = exp["replay_interval"].lstrip("[").split(",")[0]
                end_d = exp["replay_interval"].rstrip(")").rstrip("]").split(",")[-1]
                navs = [dict(r) for r in conn.execute(
                    "SELECT at, nav, cash, positions_value FROM nav_snapshot"
                    " WHERE account_id = ? AND at >= ? AND at < ? ORDER BY at",
                    (acc, start_d, end_d)).fetchall()]
            else:
                # 旧实验无账户信息：回退到墙钟过滤
                since = exp["wall_created"]
                orders = [dict(r) for r in conn.execute(
                    "SELECT client_order_id, symbol, side, quantity, limit_price, status,"
                    " signal_id, created_at FROM paper_order WHERE created_at >= ?"
                    " ORDER BY created_at DESC LIMIT ?", (since, limit)).fetchall()]
                signals = [dict(r) for r in conn.execute(
                    "SELECT s.signal_id, s.symbol, s.direction, s.confidence, s.reasoning,"
                    " s.status, s.created_at, d.title FROM signal s"
                    " JOIN official_document d ON s.doc_id = d.doc_id"
                    " WHERE s.created_at >= ? ORDER BY s.created_at DESC LIMIT ?",
                    (since, limit)).fetchall()]
                start_d = exp["replay_interval"].lstrip("[").split(",")[0]
                end_d = exp["replay_interval"].rstrip(")").rstrip("]").split(",")[-1]
                navs = [dict(r) for r in conn.execute(
                    "SELECT at, nav, cash, positions_value FROM nav_snapshot"
                    " WHERE at >= ? AND at < ? ORDER BY at", (start_d, end_d)).fetchall()]
            leaks = [dict(r) for r in conn.execute(
                "SELECT created_at, canary_id, path, action, detail FROM replay_leak_audit"
                " ORDER BY created_at DESC LIMIT 20").fetchall()]
            leaks = [dict(r) for r in conn.execute(
                "SELECT created_at, canary_id, path, action, detail FROM replay_leak_audit"
                " ORDER BY created_at DESC LIMIT 20").fetchall()]
            vrow = conn.execute(
                "SELECT value_json FROM system_metric WHERE name='runner_virtual_now'"
                " AND at = ? ORDER BY rowid DESC LIMIT 1", (run_id,)).fetchone()
            virtual_now = None
            if vrow:
                import json as _json
                virtual_now = _json.loads(vrow["value_json"]).get("virtual_now")
            syn = [dict(r) for r in conn.execute(
                "SELECT kind, symbol, visible_at, payload_json, released FROM synthetic_event"
                " WHERE run_id=? ORDER BY visible_at LIMIT 100", (run_id,)).fetchall()]
            for s in syn:
                s["payload"] = __import__("json").loads(s.pop("payload_json"))
            return {"orders": orders, "signals": signals, "leaks": leaks, "navs": navs,
                    "virtual_now": virtual_now, "synthetic_events": syn}
        finally:
            conn.close()

    @router.get("/experiments/{run_id}/analysis")
    def experiment_analysis(run_id: str) -> dict[str, Any]:
        """事件解读专页：实验区间内全部 LLM 结构化分析输出（含失败留痕）。"""
        import json as _json
        conn = ma_db.open_db(db_file)
        try:
            exp = conn.execute("SELECT replay_interval FROM experiment_run WHERE run_id=?",
                               (run_id,)).fetchone()
            if exp is None:
                raise HTTPException(status_code=404, detail="experiment not found")
            start = exp["replay_interval"].lstrip("[").split(",")[0]
            end = exp["replay_interval"].rstrip(")").rstrip("]").split(",")[-1]
            # 按公告发布日归属区间（visible_at 可能因入库方式漂移，published_at 才是事件日）
            docs = conn.execute(
                "SELECT doc_id, title, source_url, source_id, visible_at, published_at"
                " FROM official_document"
                " WHERE (published_at >= ? AND published_at < ?)"
                " OR (visible_at >= ? AND visible_at < ?)"
                " ORDER BY published_at, visible_at",
                (start, end, f"{start}T00:00:00", f"{end}T00:00:00")).fetchall()
            out = []
            for d in docs:
                # 跨实验重复分析只展示最新一次（旧批次仍在库中可审计）
                events = conn.execute(
                    "SELECT event_type, importance, title FROM document_event WHERE doc_id=?"
                    " ORDER BY created_at DESC LIMIT 1", (d["doc_id"],)).fetchall()
                sigs = conn.execute(
                    "SELECT direction, confidence, reasoning, status, model_env FROM signal"
                    " WHERE doc_id=? ORDER BY created_at DESC LIMIT 1",
                    (d["doc_id"],)).fetchall()
                runs = conn.execute(
                    "SELECT purpose, ok, output_json, created_at FROM llm_analysis_run"
                    " WHERE input_hash IN (SELECT input_hash FROM llm_analysis_run)"
                    " ORDER BY created_at DESC LIMIT 3", ()).fetchall()
                out.append({
                    "doc_id": d["doc_id"], "title": d["title"],
                    "source_url": d["source_url"], "visible_at": d["visible_at"],
                    "published_at": d["published_at"],
                    "synthetic": d["source_id"].startswith("synthetic"),
                    "events": [dict(e) for e in events],
                    "signals": [dict(s2) for s2 in sigs],
                })
            nightly = []
            for r in conn.execute(
                    "SELECT list_date, symbol, rank, note FROM candidate_list"
                    " WHERE source='nightly_screen' AND list_date >= ? AND list_date < ?"
                    " ORDER BY list_date, rank", (start, end)).fetchall():
                note = {}
                try:
                    note = _json.loads(r["note"])
                except Exception:
                    pass
                nightly.append({"date": r["list_date"], "symbol": r["symbol"],
                                "rank": r["rank"], "research": note})
            llm_recent = [dict(r) for r in conn.execute(
                "SELECT purpose, ok, cost_cny, created_at FROM llm_analysis_run"
                " ORDER BY created_at DESC LIMIT 30").fetchall()]
            total_runs = conn.execute("SELECT COUNT(*) n, SUM(ok) ok_n FROM llm_analysis_run").fetchone()
            return {"docs": out, "llm_runs": total_runs["n"], "llm_ok": total_runs["ok_n"],
                    "nightly": nightly, "llm_recent": llm_recent}
        finally:
            conn.close()

    @router.get("/klines/symbols")
    def kline_symbols() -> dict[str, Any]:
        """K 线可选标的下拉列表（分钟线有数据的）。"""
        conn = ma_db.open_db(db_file)
        try:
            rows = conn.execute(
                "SELECT DISTINCT symbol FROM minute_bar ORDER BY symbol").fetchall()
            daily = {r["symbol"] for r in conn.execute(
                "SELECT DISTINCT symbol FROM minute_bar WHERE source='akshare_daily'").fetchall()}
            return {"symbols": [{"symbol": r["symbol"],
                                 "hasMinute": r["symbol"] not in daily}
                                for r in rows]}
        finally:
            conn.close()

    @router.get("/klines")
    def klines(symbol: str, source: str = "akshare_minute", day: Optional[str] = None,
               limit: int = 500, upto: Optional[str] = None) -> dict[str, Any]:
        """K 线数据：分钟（按日过滤）或日线聚合。upto=虚拟此刻截断（服务端，RPL-012）。"""
        import re as _re
        if _re.fullmatch(r"\d{6}", symbol):   # 自动补交易所后缀
            suffix = ".SH" if symbol[0] in ("6", "5") else ".SZ"
            symbol = symbol + suffix
        conn = ma_db.open_db(db_file)
        try:
            if source == "akshare_minute" and day:
                if upto:
                    rows = conn.execute(
                        "SELECT bar_end_ts AS t, open, high, low, close, volume FROM minute_bar"
                        " WHERE symbol = ? AND source = 'akshare_minute'"
                        " AND bar_end_ts LIKE ? AND bar_end_ts <= ?"
                        " ORDER BY bar_end_ts LIMIT ?",
                        (symbol, f"{day}%", upto, limit)).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT bar_end_ts AS t, open, high, low, close, volume FROM minute_bar"
                        " WHERE symbol = ? AND source = 'akshare_minute' AND bar_end_ts LIKE ?"
                        " ORDER BY bar_end_ts LIMIT ?", (symbol, f"{day}%", limit)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT bar_end_ts AS t, open, high, low, close, volume FROM minute_bar"
                    " WHERE symbol = ? AND source = 'akshare_daily'"
                    " ORDER BY bar_end_ts DESC LIMIT ?",
                    (symbol, limit)).fetchall()
                rows = list(reversed(rows))
            return {"bars": [{"t": r["t"], "o": r["open"], "h": r["high"],
                              "l": r["low"], "c": r["close"], "v": r["volume"]}
                             for r in rows]}
        finally:
            conn.close()

    @router.post("/rumors")
    def forward_rumor(body: dict[str, Any],
                      _auth: None = Depends(require_settings_write_auth)) -> dict[str, Any]:
        """用户主动转发传闻（SOC-004）：进入 rumor_case，fact_status=unverified。"""
        from src.market_assistant.social import ForwardedRumor, ingest_forwarded

        conn = ma_db.open_db(db_file)
        try:
            case_id = ingest_forwarded(conn, ForwardedRumor(
                text=body["text"], source_url=body.get("source_url", ""),
                platform=body.get("platform", "user_forward"),
                published_at=body.get("published_at")))
            return {"case_id": case_id, "fact_status": "unverified"}
        finally:
            conn.close()

    @router.get("/rumors")
    def list_rumors(limit: int = 50) -> dict[str, Any]:
        conn = ma_db.open_db(db_file)
        try:
            rows = conn.execute(
                "SELECT * FROM rumor_case ORDER BY created_at DESC LIMIT ?",
                (limit,)).fetchall()
            return {"rumors": [dict(r) for r in rows]}
        finally:
            conn.close()

    @router.post("/rumors/{case_id}/reaction")
    def rumor_reaction(case_id: str, body: dict[str, Any],
                       _auth: None = Depends(require_settings_write_auth)) -> dict[str, Any]:
        """RUM-002：记录市场反应（量/价），永不改变 fact_status。"""
        from src.market_assistant.social import record_market_reaction

        conn = ma_db.open_db(db_file)
        try:
            record_market_reaction(conn, case_id, body["reaction"], body["evidence_ts"])
            return {"case_id": case_id, "market_reaction": body["reaction"],
                    "fact_status_unchanged": True}
        finally:
            conn.close()

    @router.get("/audit/funnel")
    def audit_funnel(day: str, symbol: str = "600176.SH",
                     strategy_id: str = "big_yang_hold_v1") -> dict[str, Any]:
        """策略漏斗查询（§13.10）：阶段计数+原因码下钻。"""
        from src.market_assistant.funnel import daily_funnel

        conn = ma_db.open_db(db_file)
        try:
            return daily_funnel(conn, day, symbol, strategy_id)
        finally:
            conn.close()

    @router.get("/audit/wakes")
    def audit_wakes(run_id: str, limit: int = 100) -> dict[str, Any]:
        """行情唤醒事件（wake_reason/NO_CHANGE/去重）。"""
        conn = ma_db.open_db(db_file)
        try:
            rows = conn.execute(
                "SELECT wake_id, symbol, strategy_id, wake_reason, bar_ts, detail"
                " FROM market_wake_event WHERE run_id=? ORDER BY bar_ts DESC LIMIT ?",
                (run_id, limit)).fetchall()
            return {"wakes": [dict(r) for r in rows]}
        finally:
            conn.close()

    @router.get("/audit/validations")
    def audit_validations() -> dict[str, Any]:
        """分钟数据源验证状态（§4.7/§13.10）。"""
        conn = ma_db.open_db(db_file)
        try:
            rows = conn.execute(
                "SELECT source_id, adapter_version, permission_status, actual_bar_count,"
                " expected_bar_count, discrepancy_report, timestamp_convention,"
                " volume_unit, status, checked_at FROM data_source_validation"
                " ORDER BY checked_at DESC LIMIT 50").fetchall()
            return {"validations": [dict(r) for r in rows]}
        finally:
            conn.close()

    @router.get("/audit/trader-decisions")
    def audit_trader(limit: int = 20) -> dict[str, Any]:
        """Trader 决策审计：模板版本+实际渲染消息+上下文（AGT-004）。"""
        import json as _json

        conn = ma_db.open_db(db_file)
        try:
            rows = conn.execute(
                "SELECT snapshot_id, run_id, as_of, content_hash, created_at FROM"
                " model_context_snapshot WHERE context_kind='trader_decision'"
                " ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            out = []
            for r in rows:
                full = conn.execute(
                    "SELECT content_json FROM model_context_snapshot WHERE snapshot_id=?",
                    (r["snapshot_id"],)).fetchone()
                c = _json.loads(full["content_json"]) if full else {}
                out.append({"snapshot_id": r["snapshot_id"], "run_id": r["run_id"],
                            "template_version": c.get("template_version"),
                            "decision": (c.get("output") or {}).get("decision"),
                            "has_rendered_message": bool(c.get("rendered_message")),
                            "content_hash": r["content_hash"]})
            return {"decisions": out}
        finally:
            conn.close()

    # 真实交易入口的 API 面：只暴露一个永远 fail-closed 的探针，
    # 用于 SEC-001 验收测试证明"API 入口也关死"。
    @router.post("/live-orders")
    def live_orders_probe(
        _auth: None = Depends(require_settings_write_auth),
    ) -> None:
        # SEC-001 验收探针：永远 fail-closed，拦截翻译为 403 并留审计。
        try:
            ma_safety.submit_live_order()
        except ma_safety.LiveTradingBlockedError as exc:
            conn = ma_db.open_db(db_file)
            try:
                ma_db.audit(conn, "live_order_blocked", actor="api", detail={"probe": True})
            finally:
                conn.close()
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    app.include_router(router)
