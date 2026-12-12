"""官方来源采集（规格 P2 / 4.2 / 8.1）。

- 抓取函数可注入（测试用 fixture）；真实抓取遵守来源限流与访问控制
  （collection.respect_source_limits，bypass_access_controls 永远为 false）；
- 原始 HTML/PDF 落受控运行目录（~/.vibe-trading/market_assistant/evidence/），
  库内只存 sha256 与路径；
- 去重键 = (source_id, 标题规范化, 发布时间)；
- 断点存 source_checkpoint，心跳存 source_heartbeat；
- 没有 URL 就没有事件：无法溯源的"消息"只能进传闻层。
"""
