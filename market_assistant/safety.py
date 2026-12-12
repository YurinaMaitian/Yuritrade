"""安全封闭层（规格 P0 / SEC-001）。

本项目不提供真实券商写路径。本模块是唯一被允许表达"真实交易"
概念的地方，且它的每个出口都是 fail-closed 的。
"""

from __future__ import annotations

from typing import Any

from .config import AssistantConfig

# 硬编码常量：即使配置被绕过，订单入口也永远关闭。
LIVE_TRADING_HARD_DISABLED = True


class LiveTradingBlockedError(PermissionError):
    """真实交易尝试被拦截。此异常信息面向审计日志，不面向用户猜测。"""


def assert_no_live_trading(config: AssistantConfig) -> None:
    """校验配置层未尝试开启真实交易（配置解析期已拦截，此为纵深防御）。"""
    if config.live_trading_enabled or config.live_broker_connectors_enabled:
        raise LiveTradingBlockedError("SEC-001: 配置尝试开启真实交易，已拦截")
    if LIVE_TRADING_HARD_DISABLED and config.mode != "research_only":
        raise LiveTradingBlockedError("SEC-001: mode 不是 research_only，已拦截")


def submit_live_order(*_args: Any, **_kwargs: Any) -> None:
    """真实下单入口——永远抛出。任何 Agent/工具/代码路径调用本函数
    都会被拦截并应写入审计日志。SEC-001 要求所有真实订单入口
    fail-closed，本函数就是物理保证。"""
    raise LiveTradingBlockedError(
        "SEC-001: 真实自动下单在本项目中永远禁用（规格安全边界，任何阶段都不解除）"
    )


def safety_status(config: AssistantConfig) -> dict[str, Any]:
    """供 /api/assistant/safety 返回的安全封闭状态。"""
    return {
        "mode": config.mode,
        "live_trading_enabled": False,
        "live_broker_connectors_enabled": False,
        "live_trading_hard_disabled": LIVE_TRADING_HARD_DISABLED,
        "live_order_entry": "fail_closed",
        "bypass_access_controls": False,
        "api_assistant_namespace": "/api/assistant（独立于旧路由，不覆盖任何旧合同）",
    }
