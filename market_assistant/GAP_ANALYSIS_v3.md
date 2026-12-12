# v3 差距清单与施工批次的（2026-12-04，基于 v3.0 vs 现有代码）

现状基线：109 项 fixture 测试 + R1 真实回放（600176/11月，leak=0、
eod_blocks=0、NAV 100000→100429）+ 前端两页 + TRACE v3 矩阵
（114 ID：37 pass / 15 partial / 62 pending）。

## 批次 B1：地基（config v3 + 时间戳 + 实验生命周期）

| 工作 | 对应条款 | 验收 |
|---|---|---|
| 配置 v3：8 个新节（universe 字段改名/replay 大改/simulation_lab/archive/social/rumor/technical_strategies/smart_money） | §17 | 配置测试更新 |
| 文档时间戳扩展：occurred_at/tradable_at + "未知不得相互填充" | §4.3 | TIME 测试扩展 |
| 实验生命周期 API：start/pause/resume/cancel/compare | §13.3 | 新路由 |
| 证据等级 R0–R4 标注进页面 | §20.3 | 前端显示 |

## 批次 B2：社交/传闻/资金（§5.6 / §8.5）

| 工作 | 验收 |
|---|---|
| social_query_pack（版本化查询包：代码/别名/产品/上下游） | SOC-001 |
| 平台适配器骨架 + 用户转发入口（QQ Bot 收链接） | SOC-002/003/004 |
| 帖子版本字段（edited_at/content_version_at） | SOC-006 |
| rumor_case 模块：fact_status/market_reaction 分离、RUM-001~006 | RUM 系列 |
| data_capability_registry + SMV 数据源适配（龙虎榜/大宗/两融/ETF 份额） | SMV-001~007 |
| 金丝雀 #11~#14（能力套历史/ETF 归因/传闻放量改事实/盘后资金盘中用） | RPL 扩展 |

## 批次 B3：技术策略族（§8.4）

technical_baseline_v1 已做（退出）。补 5 个：
trend_breakout_v1（趋势突破）、pullback_reversion_v1（回撤回归）、
opening_behavior_v1（开盘行为）、event_technical_v1（混合）、
risk_overlay_v1（风险覆盖层）——独立账户分账、独立报告。

## 批次 B4：模拟实验室三模式（§13.3 / §21）

historical_pit / forward_paper / synthetic_stress 三模式 +
SIM-001~006 + 五维成绩单 + 统一点位时间轴（S/O/B/X/R/C/T 含做 T）+
服务端 virtual_now 截断 + 双 LLM 实验轨。

## 批次 B5：Archive 四进程隔离（§21.2）

staging/frozen manifest/独立泄漏审计器/运行器网络封闭（ARC-001~005）。

## 诚实标注（§2.1 强制）

所有状态用四级标注：PASS_INDEPENDENTLY_VERIFIED（沙箱+本机双跑）/
PASS_BY_USER_REPORT / PENDING_RUNTIME / NOT_TESTED。
当前 37 pass 中约 20 项可标双验证，其余按实际标。
