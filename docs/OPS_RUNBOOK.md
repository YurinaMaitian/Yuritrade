# Yuritrade 运维手册（OPS_RUNBOOK）

> v230 刷新版（2026-12-11）：运行时已独立——backend = 自有 `main.py`（不再是 vibe-trading serve）；
> 仓库已剥离 Vibe 上游文件；git 历史完整保留（物理清史 filter-repo 为可选后续项）。

> 用途：执行 agent 之间的运维交接文件。重启/排障/部署时读本文件即可操作，
> 不需要翻对话历史。用户与规划 agent 的对接口径见 MARKET_ASSISTANT_EXEC_NOTES.md。
> 最近更新：2026-12-09 凌晨（v116-v138b 全量夜；批次史见 EXEC_NOTES §87-113）

## 0. 架构速览

```
浏览器 ──(HTTPS+basic_auth)──▶ caddy :443 ─┬─ /api/*,静态 → yuritrade main :8899 (FastAPI, 自有 main.py)
                                            └─ /callback* → 8899 (QQ 回调预留,免认证)
systemd 服务（User=minds, cwd=/home/minds/yuritrade, EnvironmentFile=.env）：
  yuritrade-backend   venv/bin/python main.py         主后端（网页+API+撮合API，自有入口）
  yuritrade-qqworker    qq_outbox_worker              推送投递+发现层轮询(~5min)
  yuritrade-collect     collect_live --symbols ...    行情采集(新浪源,3s)
  yuritrade-forward     forward_live --include-candidates  模拟盘撮合引擎
数据库：/home/minds/yuritrade-data/assistant.db（SQLite WAL，多进程共享）
数据目录：~/yuritrade-data/
```

## 1. 日常巡检（1 分钟）

```bash
systemctl status yuritrade-backend yuritrade-qqworker yuritrade-collect yuritrade-forward --no-pager | grep -E "●|Active"
TOKEN=$(cat /proc/$(systemctl show -p MainPID --value yuritrade-backend)/environ | tr '\0' '\n' | grep '^API_AUTH_KEY=' | cut -d= -f2)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8899/api/assistant/live/status -o /dev/null -w "live: %{http_code}\n"
sudo lsof /home/minds/yuritrade-data/assistant.db | wc -l    # 应=4 左右（四服务+本命令）
```

## 2. 双层认证备忘（高频踩坑）

| 层 | 形态 | 位置 | 用户 |
|---|---|---|---|
| 大门 | caddy basic_auth | Caddyfile 两处 yuri 行 | yuri / mai2652128410（bcrypt） |
| 接口 | Vibe API key | .env API_AUTH_KEY → 前端 localStorage `vibe_trading_api_auth_key`（Bearer） | 自动生成串 |

**铁律：API 路径（/api/*、/sessions 等）不能配 basic_auth**——前端 fetch 的 Authorization 头会被 Bearer 覆盖导致 caddy 401 弹窗死循环。basic_auth 只保护页面和静态文件。

## 3. 常见事故与处置

### 3.1 前端弹登录窗死循环
- 先看 devtools 红色请求的 URL：`/` → 大门密码错（清站点密码重输）；`/api/*` 或 `/sessions` → 见 3.2
### 3.2 /sessions 或 API 401
- 应用层：浏览器 localStorage 的 key ≠ 服务器 .env 的 API_AUTH_KEY。取真值：`grep API_AUTH_KEY ~/yuritrade/.env`，重写 localStorage 后强刷
### 3.3 sqlite3.OperationalError: database is locked
- 事务里夹了网络/LLM 调用（铁律：BEGIN 后只干数据库活）。应急：`sudo systemctl restart yuritrade-forward`（它最常肇事）；根治见 §5 待修
### 3.4 实验假 running（runner 死了状态卡住）
- 看门狗自愈：exp_worker.reap_zombies 每轮标 failed。手动：`UPDATE experiment_run SET status='failed' WHERE run_id='...'` + 审计说明
### 3.5 改动不生效
- 大概率重启错进程或双进程抢端口：`sudo ss -tlnp | grep 8899` 对照 `systemctl show -p MainPID`，杀掉非 systemd 的
### 3.6 环境变量漂移
- 所有进程经 systemd EnvironmentFile 读 .env；改动后必须 `systemctl restart <对应服务>`。手动调试时 `set -a && source .env && set +a`
### 3.7 更新代码后
- 笔记本：zip 覆盖 → pytest 全量 → commit → push
- 服务器：`git pull && sudo systemctl restart yuritrade-backend yuritrade-qqworker`（涉及 discovery/l2_flash 时连 qqworker 一起；涉及撮合逻辑时连 forward）
- 前端：笔记本 npm run build → scp dist → 强刷（Ctrl+Shift+R）

## 4. 日志位置

| 服务 | 命令 |
|---|---|
| 后端 | `journalctl -u yuritrade-backend -n 50 --no-pager` |
| 推送/发现 | `journalctl -u yuritrade-qqworker -f`（flash=... 行=发现轮询） |
| 采集 | `journalctl -u yuritrade-collect -f` |
| 撮合 | `journalctl -u yuritrade-forward -f` |
| caddy | `journalctl -u caddy -f`（无 access log，只有 error） |

## 5. 已知待修（2026-12-09 刷新：v115 时代的旧账大部分已清）

**仍开着：**
1. reset_paper_account 遇 locked 重试（3×2s）而非 500（低优先，手动重置场景）
2. worker print 加 flush=True（journald 实时性；所有服务已 PYTHONUNBUFFERED 则忽略）
3. v138b 盘中失效退出**观察期**（§113 协议）：`journalctl -u yuritrade-forward | grep intraday_break`
   必须 0 条 failed；发现即 `git revert` v138b（forward.py 单文件）

**已清项（勿再查）**：长事务悬挂（v58 根修）/ cls 死源（v57 东财替代）/ opening 接
forward（v53+v61）/ v112 路由鉴权劈叉 / CHEAP_MODEL 未设 19 连挂（v126）/
输出上限 1200 截断（v127）/ React #31（v128）/ 议题闸门死代码（v117a）/
策略僵尸单五连（v125）/ 深研 0/0 喂料（v116）

## 5.1 盘前槽位巡检（08:30-09:10，新增）

```bash
# 8:30 后：digest 落库（preopen 模式首批；night 模式无此行属正常）
python3 -c "import sqlite3;print(sqlite3.connect('/home/minds/yuritrade-data/assistant.db').execute("SELECT day, cutoff_at, substr(themes_json,1,120) FROM premarket_digest ORDER BY day DESC LIMIT 1").fetchone())"
# 9:00 后：深研跳过属正常（旧清单已有 deep）；关注 9:05 热加载
journalctl -u yuritrade-forward --since today | grep -E "hot-reload|intraday_break|error" | tail
# 候选三源分布
python3 -c "import sqlite3;print(list(sqlite3.connect('/home/minds/yuritrade-data/assistant.db').execute("SELECT source, COUNT(*) FROM candidate_list WHERE list_date=date('now') GROUP BY source")))"
```

## 5.2 .env 变量清单（2026-12-09 版，新增项标 ★）

| 变量 | 默认 | 说明 |
|---|---|---|
| CHEAP_WORKER_MODEL | 免费 preview | 卡片/简报/摘要；建议换 deepseek flash |
| ★CANDIDATE_ANALYST_MODEL | 落回 cheap | **深研独立角色，必须配 deepseek flash** |
| TRADER_FAST_MODEL / REVIEWER_STRONG_MODEL | 未配置 | 决策链两角色；配后跑 model_benchmark+roles_audit |
| MA_DEEP_RESEARCH_SLOT | night | preopen=8:30 digest+9:00 深研；切换前看 §96 对照口径 |
| MA_WATCHER_RVOL_THRESHOLD | 3.0 | 放量异动；2.0 更灵敏（观察中） |
| MA_WATCHER_QUIET_THRESHOLD | 0.5 | 异常安静反向门（v131） |
| MA_LLM_MAX_OUTPUT_TOKENS | 1200 | 免费模型建议 4000+（v127 后 Analyzer 直读 env） |
| MA_SCREEN_DEEP / MA_REVIEW_INTERVAL_MINUTES | 20 / 5 | 深研只数 / 审议间隔 |
| TRADEBOT_API_KEY | 未配置=免鉴权 | 配了则 /outbox//real-trades 需 X-API-Key |
| MA_PUSH_MODE | filtered | all=开发观察全量推送 |

## 6. 备份

```bash
# 每日备份（cron 待加）
sqlite3 /home/minds/yuritrade-data/assistant.db ".backup /home/minds/backups/assistant-$(date +%F).db"
# 注意：.env、API key 永不进 git；备份文件权限 600
```

## 7. 扩展服务时的清单

新 systemd 服务六要素：User=minds / WorkingDirectory / EnvironmentFile / ExecStart 绝对路径（venv/bin）/ Restart=always / After 依赖对。写完 `daemon-reload && enable --now`，再用 §1 巡检。

## 8. 执行 Agent 交接纪律（传三代）

### 8.1 会话入口

新会话第一件事：读本文件 + 仓库根 `MARKET_ASSISTANT_EXEC_NOTES.md`（选型记录/批次史/执行手册/附录提示词存档）。不翻对话历史。排障和"现在该干什么"都先查这两份文档。

### 8.2 打包纪律（v50 起生效）

- 每批补丁 = **完整文件覆盖包**：包内是被改文件的完整版（不是 diff），用户解压到项目根目录直接覆盖，零手工步骤。
- **版本号每批 +1**（v50、v51、v52……），命名 `yuritrade-patches-YYYYMMDD-vNN.zip`；批次史必须同步写进 EXEC_NOTES（文档批次单独记）。
- 包内禁含：`.env`、`*.db`、`__pycache__`、`node_modules`、任何密钥/隐私数据。文档批次可把更新后的 EXEC_NOTES/OPS_RUNBOOK 一并打包。
- 部署后服务器侧版本 = 包版本；用户本机 pytest 全绿是某批次"可部署"的前提。

### 8.3 工具额度断点纪律

- 沙箱环境（无网络、无 SSH、装不了真 pytest）**不做任何"请用户手动执行"式的甩锅交付**——用户不执行代码操作。
- 额度将尽时：WIP 全部落盘（output 目录产物 + 记忆档案），在回复里写清断点位置和下一步，停干净。
- 用户说"继续"获得新额度后从断点续跑，不重头来。
- 服务器/本机命令的唯一传递方式：agent 写命令 + 预期输出 checklist，用户贴到终端执行后把输出贴回。agent 的职责是把每一步写到可无脑照做的粒度。

### 8.4 测试权威边界

- 沙箱 shim（`types.ModuleType` 伪造 raises/fixture + 按参数名注入夹具的驱动器）只验证逻辑等价；参数化测试、fixture 作用域、插件语义**以用户本机真 pytest 为准**。
- 用户本机 350 项 ×3 次全绿 = 法定结论。shim PASS 不得写成"测试通过"，只写"逻辑验证通过"。


### 8.5 外部接口纪律（用户立规，2026-12-09）

**触及任何外部接口（发送/推送/支付/登录/平台 API）之前，必须先查官方文档再写代码。**
字段语义、主动/被动模式、频控、错误码表——全部以文档为准，禁止凭同类接口经验臆测。
实案三连：①主动消息=不带 msg_id（官方定义），误带被动专用字段 msg_seq 导致
40011000；②token 端点是 bots.qq.com 而非业务域名（api.sgroup.qq.com），照搬 base
致 404、sender 自 v14 从未工作；③回调路由的 Request 类漏导入+audit 列缺 actor——
"实现了但没通一遍"的三连坟场。共同教训：外部接口每个字段先查文档、每次改动后
用冒烟脚本实测一发，再进生产。QQ 推送链三实案
40011000"请求数据异常"，推送链整整一天不通（v139g 根修）。检索关键词用"官方站+接口名+
文档/错误码"，优先官方 wiki/openapi 页。

## 9. 数据源实战档案（2026-12-07 联调日血泪版）

> 选型原则：任何聚合层（akshare 等）都是易碎适配器，**官方直连优先**；字段名漂移是常态，
> 防御式多键解析 + **先用 curl 拿真实响应再写解析器**（本日三次表头漂移实案教训）。

### 可用/禁用清单（对本项目 IP：腾讯云上海 + 校园网双重实测）

| 源 | 状态 | 接口 | 备注 |
|---|---|---|---|
| 东财 np-weblist（快讯） | ✅ 可用 | `np-weblist.eastmoney.com/comm/web/getFastNewsList` | 字段 `fastNewsList`（大写 N）、标题在 `summary`；fastColumn 100-110 已测绘（100/105/106/110=政策要闻级） |
| 东财 push2 系（快照/历史） | ❌ **禁用** | push2.eastmoney.com 等 | 对本项目 IP **从未放行**（两网络实测）；akshare 报 Push2RateLimitError；**勿重试，触发后封禁延长** |
| sina 分钟线 | ✅ 可用 | akshare sina 系 | forward 全天在用 |
| sina 日线 | ✅ 可用 | `ak.stock_zh_a_hist_sina`（1.20.46 更名自 stock_zh_a_daily） | 成交量单位=**股**（东财=手），入库 ÷100 归一 |
| 上交所官网 | ✅ 可用 | query.sse.com.cn/sseQuery（A_STOCK_CODE/COMPANY_ABBR/DELIST_DATE） | 主板 STOCK_TYPE=1、科创板 8；pageSize=10000 一次拉全 |
| 深交所官网 | ✅ 可用 | szse.cn ShowReport CATALOGID=1110 | 字段 agdm/agjc（**HTML 包裹需剥离**）/agssrq/bk；PAGESIZE 参数被忽略（恒 20/页，146 页分页兜底） |
| 北交所 | ⚠️ 未接 | — | 覆盖缺口，instrument.list_status 留位 |
| akshare stock_info_a_code_name | ❌ 已炸 | 依赖交易所网页 | 表头漂移实案，弃用 |
| 财联社 cls.cn 旧接口 | ❌ 全网死 | /nodeapi/telegraphList | Next.js 迁移杀旧口，东财快讯替代其职能 |

### 操作纪律

- 后台脚本一律 `python -u` 或 `PYTHONUNBUFFERED=1`（nohup 重定向块缓冲，"卡住"假象的元凶）
- 大流量任务（播种回填）与东财轮询**错峰**：先停 qqworker/forward → 任务 → 恢复
- 东财 push2 家族封禁后**冷却 30 分钟起步**，期间绝不重试
- 新源接入验收三步：curl 拿真实响应 → 解析器防御式多键 → 前 50 条日志人工对样

## 10. 查询口径（v116 起）

服务器**无 sqlite3 CLI**，一切库查询用 python3 heredoc：

```bash
**测试指令（用户约定，2026-12-08）**：本机验收一律
`pytest agent/tests -k market_assistant -q`（跳过 2.4 万条上游用例，约 3 分钟）。

```bash
python3 - <<'EOF'
import sqlite3
conn = sqlite3.connect('/home/minds/yuritrade-data/assistant.db')
conn.row_factory = sqlite3.Row
for r in conn.execute("SELECT ... LIMIT 10"):
    print(dict(r))
EOF
```

## 10.1 查账 SQL 实证列清单（2026-12-10 v163 增补；此前多次猜错列名的事故补丁）

> 规则：以下列名全部从建表语句提取。写任何查账 SQL 先对照本表；`discovery_item` 另有
> `filter_flags`/`triage` 两列由 triage.ensure_columns 幂等 ALTER 添加（老库可能没有）。

- **discovery_item**: `discovery_id`, `adapter_id`, `adapter_version`, `route_id`, `source_item_id`, `canonical_url`, `title`, `raw_payload_hash`, `source_published_at`, `first_seen_at`, `retrieved_at`, `official_event_id`, `fact_status`, `coverage_flags`
- **audit_log**: `id`, `at`, `actor`, `action`, `detail_json`
- **market_wake_event**: `wake_id`, `run_id`, `symbol`, `strategy_id`, `wake_key`, `wake_reason`, `bar_ts`, `detail`, `created_at`
- **system_metric**: `name`, `at`, `value_json`, `PRIMARY`
- **candidate_list**: `list_date`, `symbol`, `source`, `rank`, `note`, `PRIMARY`
- **strategy_funnel_daily**: `day`, `symbol`, `strategy_id`, `stage`, `reason`, `ref_id`, `count`, `created_at`, `PRIMARY`
- **notification**: `notif_id`, `channel`, `title`, `body`, `dedup_key`, `priority`, `status`, `attempts`, `next_retry_at`, `created_at`, `sent_at`
- **real_trade**（权威=real_trade_ddl.py，宽松版）: trade_id, account_id, symbol, side, price, amount, fee, traded_date, confirmed_at, confirmed_by, source, created_at

常用查账模板（列名已实证）：
```bash
# 快讯入库时间线
SELECT first_seen_at, adapter_id, route_id, substr(title,1,60)
FROM discovery_item WHERE title LIKE '%关键字%' AND first_seen_at LIKE '当天%' ORDER BY first_seen_at;
# 审计
SELECT at, action, substr(detail_json,1,120) FROM audit_log WHERE action LIKE '%xxx%' ORDER BY at DESC LIMIT 10;
# 唤醒
SELECT wake_reason, symbol, created_at FROM market_wake_event WHERE created_at >= datetime('now','-1 days');
# 本金
SELECT name, at, value_json FROM system_metric WHERE name='real_principal';
```
## 11. 交付纪律（2026-12-11 强化 · 血泪版）

### 11.1 含文件的回复必带 REF
- 每个含交付文件的回复，结尾固定 REF 行（沙箱无用户入口，REF 是唯一下载桥）。
  漏给时用户发"ref"即补全当天清单。
### 11.2 前端工具链是 npm（非 pnpm）
- 笔记本前端：npm install <pkg> / npm run build / scp dist。文档中 pnpm 字样是笔误。
### 11.3 部署验证指纹法（v173 立规，已两次立功）
- 前端构建在组件内留字符串指纹（如 '[lw-build vN]'）；部署后控制台跑：
  fetch([...document.scripts].map(s=>s.src).find(u=>u.includes('index'))).then(r=>r.text()).then(t=>console.log(t.includes('指纹')))
  → false = 部署/缓存问题，true = 才查代码。查全部 chunk 需遍历 scripts。
### 11.4 手工步骤清零原则
- 交付物含"用户手工粘贴/编辑"步骤=故障模式（v183 路由补丁被跳过实案）。原则：
  拿不到全文的文件不碰；改设计消灭手动步骤（v185 NAV 内嵌 overview 是正例）；
  必须手工时给锚点+验证命令（grep -c 期望输出）。
### 11.5 post-snapshot 文件清单（执行 agent 无全文，需用户提供）
- ~~agent/src/api/assistant_routes.py 快照后文件~~（v230 已入仓库主线，此风险关闭）
  需求阻塞；获取方式：cat 全文一次性给出，此后全量覆盖交付
- 同类风险文件：任何 v156+ 批次的 .py 若不在交付包基线中，先问用户要全文再动

## 12. 时区债族谱（五案例 · 2026-12-11 封档）

| # | 案例 | 根因 | 正解 |
|---|---|---|---|
| 1 | 库存 UTC/显示 +8 双转换（v62/v82 等三次） | 存取口径混 | 库存 UTC、显示边界转换 |
| 2 | 时段门控用 UTC 判北京时段（v63.2） | 门控前未归一化 | 门控先 +08:00 |
| 3 | forward bar_ts vs 墙钟竞态（v114.3） | bar 时间≠墙钟 | 竞价豁免等按 bar 口径 |
| 4 | K线库渲染 UTC vs 北京墙钟（v187-191 七连错） | 依赖库时区配置行为 | 恒等式推导：显示值=UTC(输入)→喂 Date.UTC(墙钟分量) |
| 5 | 混合格式时间串（裸串/+08:00 后缀并存） | 写入方不一 | 解析层按形态分支或写入端统一 |
- 总原则：**配置不可靠时，编码层确定性是最终答案**；两个事实（数据本义+库行为）不齐
  不出手；有实证基线禁止叠未证实改进。

## 13. 定时槽位设计规则（v193 立规）
- 禁止"分钟 == 精确值"门挂在可变间隔循环上（15:00 后夜间间隔放宽→相位抖动丢槽，
  12-10 缺候选实案）。正解：>= 窗口 + 日一次幂等守卫（如 15:10 槽=首次 ≥15:10 的
  tick 触发，_last_screen_day 挡重复）。

## 14. 排障方法排序（2026-12-11 固化）
1. 审计表（audit_log 实证列清单见 §10.1）→ 2. 指纹验证部署 → 3. 探针/最小复现 →
4. 日志 → 5. 推理（最后）。错误理论链（阴阳库/双进程/预算/429）的教训：推理必须
排在仪器之后。
