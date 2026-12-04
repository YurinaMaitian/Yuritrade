# market_assistant（MVP v0.1，P0）

本项目新增前向业务模块，挂载于 `/api/assistant/`，独立于旧路由，不覆盖任何旧合同。

## 安全边界（SEC-001，永远生效）

- `mode` 仅允许 `research_only`；配置文件中尝试开启 `live_trading_enabled` /
  `live_broker_connectors_enabled` 会在解析期直接报错。
- `safety.submit_live_order()` 是唯一的"真实下单入口"，物理 fail-closed，
  任何 Agent / 工具 / API 路径调用它都会被拦截并写入审计日志。
- 不提供真实券商凭据存储，不接入任何 broker connector。

## 存储

独立 SQLite WAL：`~/.vibe-trading/assistant.db`（可用环境变量
`MARKET_ASSISTANT_DB` 覆盖，测试注入临时路径）。只存元数据、哈希、路径
与账目；原始 PDF/HTML/JSON 落受控运行目录，不进库。

迁移按版本递增（`schema_migrations` 表），P0 = version 1：
experiment_config / audit_log / data_source / source_checkpoint /
source_heartbeat / trading_calendar / instrument_rule / system_metric。
后续阶段各自追加版本，不改写已发布迁移。

## 与旧 paper_trade 的关系

复用其纯函数（rules / volume_policy / corporate_actions / reconcile 思路）。
两处口径按本项目规格新写，不复用官方实现：

1. 费用：最低佣金**每订单只收一次**，比例费用逐笔累计（规格 PT-FEE-001；
   官方 pt-v1.3 是一笔订单多次成交收多次最低佣金，与本项目冲突）。
2. 成交量：同一 bar 所有订单**共享一个成交量预算**（规格 10.3.7；
   官方 volume_share 是每单独立上限）。

## P0 范围

配置校验（规格 17 节全部默认值）、DB 迁移、安全状态端点、日历查询。
P1 broker/（前向撮合+T+1 批次）、P2 sources+notifications、P3 网页，
随阶段追加迁移与路由。

## API（P0 子集）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /api/assistant/health | 健康检查 + research_only 标识 |
| GET | /api/assistant/safety | 安全封闭状态 |
| GET | /api/assistant/config | 当前生效配置 |
| POST | /api/assistant/config/validate | 校验配置提案（写保护） |
| GET | /api/assistant/calendar?trade_date=YYYY-MM-DD | 日历查询，无记录返回 is_open=null |
| POST | /api/assistant/live-orders | SEC-001 探针，永远 403 式拒绝 |
