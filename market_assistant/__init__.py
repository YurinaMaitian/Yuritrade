"""market_assistant: 前向市场辅助业务模块（MVP v0.1）。

本包是《Agent 市场交易辅助项目执行规格》的实现载体，独立于
``src/tools/paper_trade`` 的旧合同。复用其纯函数，新写前向业务模块。

最高安全边界：禁止真实自动下单；本包不提供任何真实券商写路径。
"""

from __future__ import annotations

MODULE_VERSION = "0.1.0-p0"

__all__ = ["MODULE_VERSION"]
