# v4 规格对账报告（2026-12-05，全文 287 条硬条款逐条核对）

> 结论先行：P0-P1 核心与 P6A 主干已落实；但有 **4 处与硬条款相抵触的实现偏差**、
> **1 处配置与代码不一致**、以及按规格估算约 **77 项 pending 能力**。以下为完整账目。

## A. 与硬条款相抵触的实现偏差（必须正视，按严重度排）

| # | 条款 | 我们的实现 | 偏差性质 |
|---|---|---|---|
| A1 | §0#12 / §8.6.6 / §16"LLM 只做研究…不直接生成订单" | **事件路径：LLM direction → signal → 直接下单**（pipeline.on_signal），未走 EntryPlan/Trader 审议 | 架构性偏差。缓解：Trader 消融层可选；根治=事件信号也过 EntryPlan 生成器 |
| A2 | §21.2/§4.6/§16"历史模拟运行进程不得访问实时网络" | replay_minute 运行中抓预热日线+分钟（warmup/fetch_minutes） | 务实偏差（史料未冻结的代价）。根治=抓取前移至 Archive Builder 阶段 |
| A3 | §17 `replay.independent_database_per_run: true` | 全实验共享一个 db（账户隔离在表级） | **配置与代码不一致**——要么改配置为 false 并说明，要么真做独立库 |
| A4 | §10.6 创建订单必须含 `decision_id`；§21.10 实验清单必填字段 | paper_order 无 decision_id；experiment_run 缺 parent_run_id/strategy_id/config_hash/universe_snapshot_id/code_commit 等 | 可复现性字段缺失，P6 退出会卡 |
| A5 | §20.3"所有实验、页面和报告必须显示证据等级 R0-R4" | 后端 report 有 disclaimer，**前端无任何 R 级标识** | 展示层缺口，半天工作量 |

## B. 未实现能力（按优先级分三档）

### B1 高优先（影响评审与日常可用）
1. **§5.4 关注分公式**（direction×materiality×relevance×source_trust×novelty×decay + 因子理由留痕）——目前只有 direction+confidence
2. **§8.2 量比三件套**（rvol_bar/rvol_cum/robust_z + 分桶）——VOL-001~003 无法验收
3. **§8.4 策略族 8 缺 6**：annual_line_reclaim / monthly_support / support_break_exit / trend_breakout / pullback_reversion / opening_behavior / event_technical / risk_overlay（已做：technical_baseline 退出 + big_yang）
4. **§5.1 四级去重的 3-4 级**（SimHash/事件聚类，EV-002 完整版）
5. **§5.2 事件版本链**：更正/撤回/澄清削弱原结论（EV-004；document_content_version 表已在，业务未接）
6. **§15 复盘记录四表**（premarket_plan/intraday_decision/postmarket_review/user_note）+ 复盘包导出
7. **§13.5 五维成绩单前端展示**（后端已算）
8. **§21.11 金丝雀 #11-16**：数据能力套历史/ETF 归因/传闻放量改事实状态/盘后资金盘中用/当前复权回填历史/当月月线未来值（已实现约 9 条中的前类）

### B2 中优先（P6/P7 验收前必须）
9. **§21.2 Archive 四进程隔离**（ARC-001~005：staging/manifest/独立泄漏审计器/运行器断网）
10. **§20.1 对照账户与消融执行**：基准/技术-only/消息+技术分账；MA20 门开/关、Trader 开/关 实际跑对照
11. **§10.6 paper 最小 API**（accounts/orders/fills/positions/ledger/reconcile + decisions/{id}）
12. **§4.4 动态行情池四层**（官方元数据广泛接入仍是 0，UNI-001 实质未动）
13. **§6 政策五字段模块、§7 财报事实包**（POL/FIN 系列实质未动）
14. **§14 QQ 通道 + §11.2 QQ 上报 + REAL-003 冲正 + 风险状态机**
15. **§4.3 时间戳补全**：occurred_at / first_seen_at / tradable_at
16. **§22.6 ReviewAgent 强模型复盘**

### B3 低优先（长期）
17. §23 运维监控（worker 心跳告警、磁盘分级降级、OPS-001~004）
18. §13.2 前向实验室独立页面、§13.8 规则策略关系页
19. §11.3 真实账户成本口径选择（FIFO/移动加权）
20. replay 全局预算执行器
21. AGT-003 模型知识截止可核验证据存证

## C. 配置与代码不一致（小但扎眼）
- `replay.independent_database_per_run/evidence_namespace/budget` = true 但代码共享库（见 A3）
- `technical_strategies.enabled_research_ids` 列了 9 个策略，代码只有 2 个（配置≠能力清单）

## D. 已落实且经真实数据验证的（不用返工）
热路径/双通道通知/证据链（写后复读+双哈希）/DOC 系列/TimeGate（as_of fail-closed+盘后规则）/
DualClock+回拨探测/ReplayDataGateway 9 类金丝雀/T+1 批次+每订单一次最低佣金+共享预算/
TTL 首根语义/账户隔离/虚拟时间戳/按日混合粒度（SIM-005 诚实降级）/策略漏斗+16 原因码/
big_yang EntryPlan 全链/MarketWatcher 定期审议接入/Trader 合同+提案隔离/数据源验证框架/
夜间候选两步管线/五维成绩单后端/实验生命周期+点击即跑/审计四端点/解读专页/
thinking 开关/R0 页面标注在 report。

## E. 建议的修正顺序
1. 先修 A 组（A1 事件信号过 EntryPlan、A3 配置对齐、A5 R 级标识）——都是 1-2 天量级
2. B1 按 1→2→3 推进（关注分→量比→策略族三个）
3. 消融执行（B2-10）需要在 A1 落地后进行，否则对照无意义
