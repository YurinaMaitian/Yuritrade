# market_assistant（MVP v0.1，P0–P5 全阶段）

本项目新增前向业务模块，挂载于 `/api/assistant/`，独立于旧路由，不覆盖任何旧合同。

## 安全边界（SEC-001，永远生效）

- `mode` 仅允许 `research_only`；配置尝试开启 `live_trading_enabled` /
  `live_broker_connectors_enabled` 在解析期即报错。
- `safety.submit_live_order()` 是唯一"真实下单入口"，物理 fail-closed；
  API 探针 `POST /api/assistant/live-orders` 返回 403 并写审计。
- 不提供真实券商凭据存储，不接入任何 broker connector。

## 模块地图（数据流）

```
sources/collector   抓取(可注入fetcher) → 证据落盘 → 去重入库 → 断点/心跳
notifications/outbox  outbox 为准；web 通道先行，qq 延后；指数退避；dedup_key 防重复
llm/analyzer        结构化输出必填(失败重试1次) → 日预算¥20 → 超限降级 rules_only_and_alert
signals             无 doc_id 不生成信号；trace_signal 全链路溯源
pipeline            信号 → 四重限额限价单 → 收盘对账(不一致阻断) → NAV 快照
broker/engine       decision_ts 锚定撮合；共享bar成交量预算；T+1批次；每订单一次最低佣金
broker/store        账目落库 + 重启恢复(幂等键)
real_portfolio      真实成交两步确认；append-only；FIFO批次；T+1校验(qq白名单延后)
fundamentals        财务事实 PIT 版本化(按公告日生效)；未知返回 None 不置 0
relations           产业链关系评审流(approve后生效)；max_hops=2传导；markdown快照
```

## 存储

- 独立 SQLite WAL：`~/.vibe-trading/assistant.db`（`MARKET_ASSISTANT_DB` 可覆盖）。
  迁移版本 1–5，幂等递增：v1 运维/审计/日历/证券规则，v2 模拟账目六表，
  v3 文档/事件/信号/通知/LLM 运行，v4 真实成交/持仓，v5 财务事实。
- 原始 HTML/PDF 落 `evidence/<source_id>/<sha256>.html`，库只存哈希与路径。
- LLM 只记 input_hash + 结构化输出 + 费用，prompt 原文不落库。
- 所有金额 Decimal 字符串列，禁止浮点进账本。

## API 一览

| 方法 | 路径 | 阶段 |
|---|---|---|
| GET | /api/assistant/health · /safety · /config | P0 |
| POST | /api/assistant/config/validate | P0 |
| GET | /api/assistant/calendar?trade_date= | P0 |
| POST | /api/assistant/live-orders（403 探针） | P0 |
| GET | /api/assistant/notifications | P2 |
| GET | /api/assistant/signals · /nav | P3 |
| POST/GET | /api/assistant/real-trades[/{id}/confirm] | P4 |
| POST | /api/assistant/relations[ /review] · GET /relations/snapshot.md | P5 |

## 与旧 paper_trade 的关系

复用其纯函数思想；费用口径（每订单一次最低佣金，PT-FEE-001）与成交量口径
（同一 bar 共享预算，10.3.7）按本项目规格实现，**不复用**官方 v1.3 实现。

## 已知边界（诚实清单）

- 分钟线/快照 retention 配置存在但对应表未建（P2 只落心跳）。
- 调度 runner（把 pipeline 串成循环）、真实源 HTTP 抓取、QQ 通道、前端页面 = 运行态待做。
- P6 前向观察（60 交易日 + 100 独立事件）只能真实运行积累，回放不能替代评审。
