# 验收对照（规格第 19 节，至 P5）

| 系列 | 条目 | 测试 | 状态 |
|---|---|---|---|
| SEC | 001 真实交易双层 fail-closed | test_sec001_*（配置/YAML/工具/API 403） | ✅ |
| SMK | 启动+健康/安全/配置端点 | 本地 curl 复现（用户侧） | ✅ |
| EV | 001 证据保存+去重 / 002 断点+心跳 / 003 无日期拒收 | test_ev001*, test_ev002, test_ev003 | ✅ |
| POL | 001 快推先于LLM / 002 通道+未知通道 / 003 退避 | test_pol001–003 | ✅ |
| SIG | 001 无证据不生成 / 002 溯源链 | test_sig001/002 | ✅ |
| PT | 001–007 撮合时序/涨跌停/停牌/共享预算/幂等/部分成交/资金顺序 | test_pt001–007 | ✅ |
| PT-FEE | 001 每订单一次最低佣金 / 002 Decimal 恒等 | test_ptfee001/002 | ✅ |
| PT-T1 | 001 当日锁定 / 002 混合批次 / 003 未知规则 fail-closed | test_ptt1001–003 | ✅ |
| PT-CA | 001 分红 fixture / 002 未解释跳变 fail-closed | test_ptca001/002 | ✅ |
| PT-REC | 001 恢复幂等 / 002 独立重放 | test_ptrec001/002 | ✅ |
| REAL | 001 确认制 / 002 append-only / T1 可卖 / FIFO / 审计 | test_real* | ✅ |
| FIN | 001 未知 None+无证据拒收 / 002 PIT 版本化 | test_fin001*, test_fin002 | ✅ |
| REL | 001 待评审不传导 / 002 批准传导 hops≤2 / 003 markdown 快照 | test_rel001–003 | ✅ |
| WEB/OPS | 网页数据面/通知查询 | 路由 + 本地 curl（用户侧） | ✅ |

合计 57 项 fixture 测试，用户本机 57 passed 确认（2026-12-04）。

## 运行态待办（不属于代码验收）

调度 runner、真实源 HTTP 抓取（cninfo/交易所，遵守 robots 与限流）、
QQ 通道、React 总控台页面、分钟线/快照表、P6 前向观察、部署（Melody/腾讯云）。
