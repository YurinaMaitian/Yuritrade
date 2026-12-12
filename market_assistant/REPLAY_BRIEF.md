# 回放模式设计简报（供方案讨论）

## 目标

把"现在"伪装成过去某区间，闭环跑通：历史消息 → LLM 分析 → 信号 →
限额下单 → 撮合 → NAV/复盘。验证链路通畅性、参数合理性、费用可控性；
**不替代 P6 前向评审**（样本声明：量多少标多少，不足即"无足够证据"）。

## 注入缝（现有代码已具备，全部可注入）

| 关注点 | 注入点 | 说明 |
|---|---|---|
| 时钟 | pipeline.on_signal(decision_ts=…) / engine | 虚拟时间逐日推进 |
| 事件源 | Collector.ingest(RawDocument) | 历史公告列表直接喂，无需网络 |
| LLM | Analyzer(call_llm=…) | 可真调用（费用计入预算）或结构化 fixture |
| 行情 | engine.on_bar(Bar) | 历史日线/分钟线 → Bar；复用 P1 全部撮合语义 |
| 推送 | Dispatcher(senders={...}) | 录制 channel 代替 web |
| 存储 | open_db(path) / evidence_root 参数 | 物理隔离 |

## 数据分离（硬要求）

- 独立库：`MARKET_ASSISTANT_DB=replay/assistant-replay.db`（空库自动迁移 v1–5）
- 独立证据根：evidence_root 指向 replay 目录
- 独立配置：MARKET_ASSISTANT_CONFIG 指向 replay yaml（预算可单独设）
- 审计、指标、快照全部落在回放库，与正式库零交叉

## 时间假设（必须保守并写进报告）

- 公告可见时间 = 公告发布时间；**交易日 15:00 后及非交易日公告 → 下一交易日开盘可见**
- 不使用任何"未来"bar：engine 的 decision_ts 锚定天然保证（PT-001）
- 盘中突发新闻历史时间戳不可考 → 回放只覆盖公告类事件，报告须声明此偏差

## 待方案 agent 拍板的问题

1. 回放区间长度（建议 3–6 个月，覆盖 ≥60 交易日以凑观察样本，但不冒充 P6）
2. LLM 费用归属：回放调用计入正式预算还是独立预算（建议独立，防挤占）
3. 历史公告来源：cninfo 历史查询接口（可得带日期列表）vs 手工 fixture
4. 回放产出物格式：NAV 曲线 + 成交明细 + 信号命中统计 + 偏差声明
5. 回放通过后前向启动的 Gate 条件（建议：链路无阻断 + 费用预估可接受 + 限额无误杀）
