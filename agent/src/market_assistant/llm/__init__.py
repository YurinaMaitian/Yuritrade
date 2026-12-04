"""LLM 分析层（规格 10.2 / 17 llm.*）。

- 模型名只从环境变量读（CHEAP_MODEL/STRONG_MODEL），本层不保存具体名；
- 结构化输出必填：解析失败重试一次，仍失败记 llm_analysis_run(ok=0)；
- 日预算（默认 ¥20）超限 → rules_only_and_alert：不调用模型，发告警通知，
  快推/行情/风控不受影响；
- 每次调用（含失败）都记 llm_analysis_run，input_hash 保证可审计与缓存键。
"""
