# Yuritrade 服务器迁移手册（v230）——脱离 Vibe-Trading 运行时

> 前置条件（已完成 ✓）：后端独立壳 v228 本机起服验证通过；前端独立壳 v229
> 本机 build + dev 联调通过；双壳代码已 push 主干。
> 数据零迁移：assistant.db 与 .env 均在仓库外（~/yuritrade-data/ 与 ~/.env
> 体系），本手册不触碰数据。

## 第一步：本地产房（先做，服务器只克隆成品）

1. `powershell -File scripts/strip-vibe.ps1`（干跑看清单）→ `-Execute` 真删
2. `pytest agent/tests -k market_assistant -q`（应 502 绿——只删了无关文件）
3. `cd frontend && npm run build`（应通过）
4. 更新 README（Vibe 的 README 已被脚本删除，写三行新 README 占位也可）
5. `git add -A && git commit -m "refactor(docs): 物理剥离Vibe上游——仅保留yuritrade工作集" && git push`

## 第二步：服务器新房（约 20 分钟，全程旧服务在线、随时可回退）

```bash
# 1. 克隆新房（新目录名，与旧 ~/yuritrade 并存互不影响）
cd ~ && git clone <你的新仓地址> yuritrade-app && cd yuritrade-app

# 2. 精瘦 venv（六个依赖）
python3 -m venv venv
venv/bin/pip install -r requirements.txt

# 3. 密钥迁移（.env 永不入 git——从旧目录复制）
cp ~/yuritrade/.env ~/yuritrade-app/.env
# 核对 .env 中数据路径为绝对路径（~/yuritrade-data/... 或 /home/minds/yuritrade-data/...），无需改动

# 4. 前端产物（笔记本 build 的 dist scp 上来；或服务器临时装 node——不推荐，走 scp）
#    笔记本: cd frontend && npm run build && scp -r dist minds@<服务器>:/home/minds/yuritrade-app/frontend/

# 5.  systemd 五服务换房（ExecStart/WorkingDirectory 指向 yuritrade-app）
sudo systemctl edit --full yuritrade-backend
#   WorkingDirectory=/home/minds/yuritrade-app
#   ExecStart=/home/minds/yuritrade-app/venv/bin/python main.py
sudo systemctl edit --full yuritrade-qqworker yuritrade-collect yuritrade-forward yuritrade-flashwatch
#   四处 WorkingDirectory=/home/minds/yuritrade-app
#   四处 ExecStart 的 venv 路径换成 /home/minds/yuritrade-app/venv/bin/python
#   （-m market_assistant... 模块路径不变）

# 6. 五服务重启 + 巡检
sudo systemctl restart yuritrade-backend yuritrade-qqworker yuritrade-collect yuritrade-forward yuritrade-flashwatch
# 按 OPS_RUNBOOK §1 一分钟巡检 + journalctl 各服务 -n 30 无 import 错误
curl -s -H "Authorization: Bearer $(grep API_AUTH_KEY ~/yuritrade-app/.env | cut -d= -f2)"   http://127.0.0.1:8899/api/assistant/live/status | head -c 200
# 7. QQ 链路冒烟：随便触发一条快讯直推或等对公测一条
```

## 第三步：验收与回退

- **验收清单**：巡检四服务 active / live-status 200 且有数据 / QQ 推送到达 /
  工作台页面可开、K线渲染、简报与直推正常跑一轮
- **回退**（任何一步翻车）：`sudo systemctl edit --full` 把五服务改回
  `/home/minds/yuritrade` 旧路径 + restart，30 秒内恢复旧世界；新房随后整目录删除即可
- **旧房冷冻**：验收稳定跑满一周 → `mv ~/yuritrade ~/yuritrade-vibe-bak`
  再观察一周无异常 → 整目录删除（含旧 venv，空间一并回收）

## 附录：物理删除 Vibe 历史（可选，两周后做）

工作集删除后 git 历史里仍有 Vibe 上游提交。想彻底清史：本地
`git filter-repo --path agent/src/market_assistant --path agent/tests ... --invert-paths`
（filter-repo 需 pip 安装；会改写全部 SHA）→ 强推 → 服务器 `git fetch && git reset --origin/main --hard`（新房反正已独立）。
**注意**：此步会让所有历史 SHA 变化，仅在新房稳定后执行；执行前给服务器目录再留一份 tar 备份。
