"""market_assistant API 路由（规格 10.6 最小 API 的 P0 子集）。

挂载在 /api/assistant/ 命名空间下，独立于所有旧路由，不覆盖旧合同。
写操作要求显式授权；读操作沿用本机或认证策略。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from src.market_assistant import MODULE_VERSION
from src.market_assistant import config as ma_config
from src.market_assistant import db as ma_db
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
