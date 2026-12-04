"""market_assistant.broker：前向模拟撮合与账目（规格 10.1-10.6，P1）。

与旧 paper_trade 的关系：复用其纯函数思想；费用口径（每订单一次最低
佣金，PT-FEE-001）与成交量口径（同一 bar 共享预算，10.3.7）按本项目
规格实现，不复用官方 v1.3 实现。

核心纪律：
- 一切金额为 Decimal，禁止 float 进账本；
- decision_ts 锚定：成交只能用 source_ts > decision_ts 的行情（PT-001）；
- 未知证券规则（instrument_rule 无记录）禁止新订单（PT-T1-003）；
- 公司行动 fail-closed：无人工计划时遇到无法解释的价格跳变，
  禁止新订单且 NAV 标记不完整（PT-CA-002）。
"""

from .engine import (  # noqa: F401
    Bar, BrokerEngine, CorporateActionRequired, FeeModel, Fill, InsufficientFunds,
    Order, OrderRequest, PaperAccount, Quote, TradingRuleError,
)
