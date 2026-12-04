# 真实数据回放操作手册（R1 历史回放）

> 目的：用真实历史公告 + 真实历史 K 线，跑通第一个端到端回放实验。
> 性质：R1（历史回放），**不能冒充 R3（前向）**；产出为预验证报告。

## 一、数据准备

### 1. 历史公告（事件源）
- 来源：巨潮资讯网历史公告查询接口
  `POST http://www.cninfo.com.cn/new/hisAnnouncement/query`
  参数：`pageNum/pageSize/stock=600176,orgId=…/category=/seDate=2026-06-01~2026-11-30`
- 可得字段：公告标题、`announcementTime`（毫秒时间戳）、`adjunctUrl`（PDF 路径）
- 处理成 `RawDocument`：
  - `published_at` = 时间戳转 ISO；**15:00 后或非交易日的公告 visible_at 记为下一交易日 09:00**（保守可见时间，TIME-004）
  - `content` = PDF 二进制（或先用 HTML 公告页）；`text` = 抽取正文
- 频率：遵守站点访问规则；历史查询不存在实时性要求，限速 1 req/s 起步

### 2. 历史 K 线（行情源）
- 用本仓库数据网关（离线 loaders，akshare/腾讯/东财均可）：
  - 日线：`get_market_data` 或 akshare `stock_zh_a_hist(symbol="600176", period="daily", start_date=..., end_date=..., adjust="")`
  - **必须用未复权价格**（`adjust=""`），复权价禁止进入成交路径（§8.1）
- 处理成 `Bar`：open/high/low/close/volume，source_ts 用交易日日期（日线粒度下 decision_ts 锚定以"下一交易日"为单位）

## 二、回放实验配置

```powershell
# 1. 物理隔离（独立库/配置/证据根）
New-Item -ItemType Directory -Force D:eplayun-001
$env:MARKET_ASSISTANT_DB = "D:eplayun-001ssistant-replay.db"
$env:MARKET_ASSISTANT_CONFIG = "D:eplayun-001\market_assistant.yaml"
# yaml 关键项：replay.enabled=true；llm.daily_budget_cny 建议独立设 50（与正式预算隔离）

# 2. 注入模型（agent/.env 追加）
CHEAP_MODEL = "XingChen-AGI:Xing4.1-Preview"   # 或你的便宜模型 env
```

## 三、驱动代码（组装层示例）

```python
from decimal import Decimal
from src.market_assistant import db as ma_db
from src.market_assistant.clock import DualClock
from src.market_assistant.replay_gateway import ReplayGateway, create_experiment, acquire_experiment_slot, finish_experiment
from src.market_assistant.replay_driver import AnalysisDelayModel, run_session
from src.market_assistant.broker.engine import Bar, BrokerEngine
from src.market_assistant.pipeline import ForwardLoop
from src.market_assistant.config import load_config

conn = ma_db.open_db(DB_PATH)                      # 独立回放库
cfg = load_config()
run_id = create_experiment(conn, "[2026-06-01,2026-12-01)", "run-001",
                           db_path=DB_PATH, evidence_root=EVIDENCE_ROOT, budget_cny="50")
clock = DualClock("2026-06-01T09:00:00+08:00", wall_now=lambda: ma_db.utcnow())
engine_acct = ...                                   # PaperAccount + BrokerEngine（P1）
loop = ForwardLoop(conn, engine, cfg)

day = "2026-06-01"
while day and day < "2026-12-01":
    gw = ReplayGateway(conn, run_id, day, clock=clock)
    bars = [to_bar(r) for r in load_daily_bars(day)]           # 你的加载器
    run_session(conn, gw, clock, engine, loop, day, bars,
                prices=close_prices(day),
                delay=AnalysisDelayModel("v1", 30),
                next_session=gw.next_session(day))             # 下一开市日
    day = gw_next
finish_experiment(conn, run_id)
```

## 四、产出物（预验证报告必须包含）

1. NAV 曲线 + 成交明细 + 信号命中统计（有效独立事件数分类型统计）
2. 费用合计 vs LLM 预算消耗（`llm_analysis_run` 汇总）
3. 阻断/泄漏审计：`replay_leak_audit`、`replay_eod_blocked` 计数——**非零即失败**
4. 每个信号可下钻：signal → event → doc → 证据路径/哈希（trace_signal）
5. 偏差声明：公告时间戳精度、盘后公告保守可见假设、样本量、**"不构成 P6 前向评审依据"**

## 五、诚实边界

- 盘中突发新闻的历史时间戳不可考 → 回放只覆盖公告类事件
- LLM 用真实调用：费用计入**回放独立预算**，不挤占正式预算
- 日线粒度下无盘中撮合精度，分钟级结论不外推
- R1 通过 ≠ 策略有效；Gate 只看工程/证据/时间测试（v2 §20.2）
