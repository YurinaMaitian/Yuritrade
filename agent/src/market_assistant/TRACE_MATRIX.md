# TRACE-001 追踪矩阵（规格 v2）

规则（规格 v2 TRACE-001）：禁止只说“共通过 N 项测试”；每项必须落到
测试文件 + 测试函数 + 核心断言 + 覆盖度（full/partial/none）+ 状态。
运行 `pytest agent/tests/test_market_assistant_trace_v2.py` 校验矩阵本身。

| ID | 覆盖 | 状态 | 测试 | 说明 |
|---|---|---|---|---|
| SMK-001 | 👤 | 通过 | manual | 用户本机 curl 复现通过（2026-12-04） |
| SEC-001 | ✅ | 通过 | test_sec001_config_entry_blocked、test_sec001_yaml_proposal_blocked、test_sec001_tool_entry_blocked、test_sec001_safety_status_all_closed | API 403 探针本地 curl 复现 |
| EV-001 | ✅ | 通过 | test_ev001_evidence_saved、test_ev001b_dedup | — |
| EV-002 | ◐ | 通过 | test_ev001b_dedup | 标题级去重在；近似聚类/转载归并未实现 |
| EV-003 | — | 待实现 | — | 待事件版本管理 |
| EV-004 | — | 待实现 | — | document_content_version 表已建(v6)，逻辑未接 |
| EV-005 | ◐ | 通过 | test_llm_budget_rules_only_and_alert | 预算降级已验；超时路径未单独测 |
| POL-001 | — | 待实现 | — | 待 policies 模块 |
| POL-002 | ✅ | 通过 | config | direction_multiplier=1.0 且 hypothesis 不改交易分，配置冻结+测试断言 |
| POL-003 | — | 待实现 | — | — |
| FIN-001 | — | 待实现 | — | 待报告链 report_chain_link |
| FIN-002 | — | 待实现 | — | — |
| FIN-003 | ✅ | 通过 | test_fin002_pit_versioning | financial_fact 版本化+announced_at 生效 |
| FIN-004 | — | 待实现 | — | — |
| VOL-001 | — | 待实现 | — | 待 features 模块 |
| VOL-002 | — | 待实现 | — | — |
| VOL-003 | — | 待实现 | — | — |
| SIG-001 | — | 待实现 | — | 待 scenario 分类 |
| SIG-002 | ◐ | 通过 | test_sig001_no_evidence_no_signal | 缺证据已验；失效条件字段未纳入信号卡 |
| SIG-003 | ✅ | 通过 | config | confidence 存 Decimal 且不展示为胜率；信号卡无该字段，待 signal card 合同扩展 |
| PT-001 | ✅ | 通过 | test_pt001_decision_ts_anchor | — |
| PT-002 | ✅ | 通过 | test_pt002_limit_up_down | — |
| PT-003 | ✅ | 通过 | test_pt003_halt_zero_volume | — |
| PT-004 | ✅ | 通过 | test_pt004_shared_volume_budget | — |
| PT-005 | ✅ | 通过 | test_pt005_idempotency | — |
| PT-006 | ✅ | 通过 | test_pt006_partial_fill_then_cancel | — |
| PT-007 | ✅ | 通过 | test_pt007_sequential_funding | — |
| PT-T1-001 | ✅ | 通过 | test_ptt1001_t1_same_day_sell_blocked | — |
| PT-T1-002 | ✅ | 通过 | test_ptt1002_t1_batch_mixed_lots | — |
| PT-T1-003 | ✅ | 通过 | test_ptt1003_unknown_rule_etf_blocked | — |
| PT-FEE-001 | ✅ | 通过 | test_ptfee001_min_commission_once_per_order | — |
| PT-FEE-002 | ✅ | 通过 | test_ptfee002_decimal_precision | — |
| PT-CA-001 | ✅ | 通过 | test_ptca001_cash_dividend_fixture | — |
| PT-CA-002 | ✅ | 通过 | test_ptca002_unexplained_jump_fail_closed | — |
| PT-REC-001 | ✅ | 通过 | test_ptrec001_recovery_idempotent | — |
| PT-REC-002 | ✅ | 通过 | test_ptrec002_independent_reconcile | — |
| REAL-001 | ◐ | 通过 | test_real002_append_only_and_idempotent_confirm | 网页幂等已验；QQ client_report_id 路径未做 |
| REAL-002 | ✅ | 通过 | test_real001_pending_not_applied | — |
| REAL-003 | — | 待实现 | — | 待 reversal 记录 |
| REAL-004 | ◐ | 通过 | test_real001b_confirm_updates_positions | 可卖数量语义已验；风险提醒文案未做 |
| REAL-005 | ◐ | 通过 | test_real001_pending_not_applied | 表/账户分离；页面分开展示未做 |
| REL-001 | ✅ | 通过 | test_rel001_pending_not_transitive | — |
| REL-002 | ✅ | 通过 | test_rel002_known_window_asof | known_from/known_to 可知期 as-of 传导校验 |
| REL-003 | ◐ | 通过 | test_rel001_pending_not_transitive | 传导输出仅事件+跳数无方向；显式暴露度语义待补 |
| WEB-001 | — | 待实现 | — | 前端未开始 |
| WEB-002 | — | 待实现 | — | — |
| OPS-001 | — | 待实现 | — | 心跳表在，告警逻辑未做 |
| OPS-002 | ◐ | 通过 | test_pol003_retry_backoff | web 通道退避已验；qq 通道未接 |
| OPS-003 | ◐ | 通过 | test_disk_thresholds_must_be_ordered | 阈值校验已验；降级执行未做 |
| OPS-004 | — | 待实现 | — | — |
| DOC-001 | ✅ | 通过 | test_doc001_write_verify | 写后复读校验；篡改文件复检报错 |
| DOC-002 | ✅ | 通过 | test_doc002_reject_empty_and_error_pages、test_doc002_raw_bytes_recorded | 空/错误页/验证码页阻断+raw_bytes |
| DOC-003 | ✅ | 通过 | test_doc003_hash_conflict_blocked | 异 URL 同哈希阻断+审计告警 |
| DOC-004 | ✅ | 通过 | test_doc004_content_versioning | text_sha256 双哈希+内容版本表 |
| DOC-005 | ✅ | 通过 | test_doc005_context_snapshot、test_doc005_llm_decision_mode_labelled | 不可变上下文快照；llm_decision 标注留痕 |
| UNI-001 | — | 待实现 | — | — |
| UNI-002 | — | 待实现 | — | — |
| UNI-003 | — | 待实现 | — | — |
| TIME-001 | ✅ | 通过 | test_time001_dual_clock | 双时钟：virtual 唯一决策时间，wall 显式注入仅运维 |
| TIME-002 | ✅ | 通过 | test_time002_next_session | 下一开市日推进；无记录返回 None fail-closed |
| TIME-003 | ✅ | 通过 | test_time003_missing_as_of_fail_closed、test_time003_future_data_blocked | 缺 as_of fail-closed；未来数据阻断+审计 |
| TIME-004 | ✅ | 通过 | test_time004_after_hours_review_only | 盘后/非交易日公告 review_only，可复盘不可成交 |
| TIME-005 | ✅ | 通过 | test_time005_delay_model | 版本化固定延迟模型 v1（30s） |
| RPL-001 | ✅ | 通过 | test_rpl001_future_quotes_bars_blocked | 未来快照/bar 剔除+leak 留痕 |
| RPL-002 | ✅ | 通过 | test_rpl002_external_file_blocked | 外部文件未来 mtime 阻断 |
| RPL-003 | ✅ | 通过 | test_rpl003_future_document_blocked、test_rpl003_future_fact_blocked | 未来文档/事件/事实拦截 |
| RPL-004 | ✅ | 通过 | test_rpl004_future_universe_blocked | 宇宙身份 as_of 金丝雀 |
| RPL-005 | ✅ | 通过 | test_rpl005_relation_known_window | 关系 known_from 可知期 |
| RPL-006 | — | 待实现 | — | — |
| RPL-007 | ✅ | 通过 | test_rpl007_llm_context_blocked | LLM 上下文未来 as_of 阻断 |
| RPL-008 | ✅ | 通过 | test_rpl008_clock_rollback | 虚拟时钟回拨探测 |
| RPL-009 | ✅ | 通过 | test_rpl009_overlap_blocked | 批次区间重叠拒绝 |
| RPL-010 | ✅ | 通过 | test_rpl010_calendar_canary | 非交易日：历史可见、未来剔除 |
| RPL-011 | ✅ | 通过 | test_rpl011_llm_decision_labelled | llm_decision 污染标注留痕 |
| RPL-012 | — | 待实现 | — | — |
| RPL-013 | ✅ | 通过 | test_rpl013_isolated_namespace | 独立库/证据命名空间 |
| RPL-014 | ✅ | 通过 | test_rpl014_eod_reconcile_canary | 收盘对账金丝雀→阻断+审计 |
| EXP-001 | ✅ | 通过 | test_exp001_parallel_slots | 并发槽位 2，超额排队 |
| WEB-003 | — | 待实现 | — | — |
| WEB-004 | — | 待实现 | — | — |
| TRACE-001 | ✅ | 通过 | test_trace_matrix_valid、test_trace_covers_v1_ids、test_trace_v2_ids_pending、test_trace_test_functions_exist | TRACE_MATRIX.json 机器可读 |