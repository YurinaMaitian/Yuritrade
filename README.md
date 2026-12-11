# Yuritrade

A 股个人投顾辅助系统——消息发现、深研候选、模拟撮合、真实账本、QQ/网页双端提醒。
**已独立于 Vibe-Trading**（2026-12-11 完成运行时与仓库双脱钩，历史提交完整保留）。

## 快速开始

```bash
pip install -r requirements.txt
python main.py                 # 后端 http://127.0.0.1:8899（API_AUTH_KEY 未配时仅本机可访问）
cd frontend && npm install && npm run dev    # 前端开发模式（5173，代理到 8899）
```

生产部署、五服务运维与事故处置见 `docs/OPS_RUNBOOK.md`；
选型与批次史见 `MARKET_ASSISTANT_EXEC_NOTES.md`。

> 研究辅助与模拟工具，不构成投资建议；真实交易永远由用户人工执行。
