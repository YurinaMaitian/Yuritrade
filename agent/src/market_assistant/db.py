"""assistant.db：独立 SQLite WAL 数据库（规格 2.3 / 16）。

原始 PDF/HTML/JSON 不落库（落受控运行目录），本库只存元数据、哈希、
路径和账目。P0 只建运维与安全所需的核心表；业务表随 P2~P5 阶段
以新迁移版本追加，不得改写已发布迁移。

所有资金相关计算使用 Decimal/整数最小货币单位，本层不提供浮点
账目列。
"""

from __future__ import annotations

try:
    from dotenv import load_dotenv
    load_dotenv()          # 自动向上查找 .env：从 db.py 所在目录爬到仓库根
except ImportError:
    pass                   # 无 dotenv 的环境（如测试）静默跳过

import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

SCHEMA_VERSION = 32

# v6 迁移（对齐规格 v2）：证据链/时间戳/LLM 快照/回放与全市场表。
# 既有表加列用幂等 ALTER；新表走 CREATE IF NOT EXISTS。
_SCHEMA_V6 = """
CREATE TABLE IF NOT EXISTS evidence_file (
    evidence_id  TEXT PRIMARY KEY,
    doc_id       TEXT NOT NULL,
    path         TEXT NOT NULL,
    byte_count   INTEGER NOT NULL,
    sha256       TEXT NOT NULL,
    media_type   TEXT NOT NULL,
    verified     INTEGER NOT NULL DEFAULT 0,   -- DOC-001：写后复读校验通过才=1
    verified_at  TEXT,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_content_version (
    content_version_id TEXT PRIMARY KEY,
    doc_id             TEXT NOT NULL,
    version            INTEGER NOT NULL,
    text_sha256        TEXT NOT NULL,
    content_version_at TEXT NOT NULL,          -- 原文/更正生效时间
    created_at         TEXT NOT NULL,
    UNIQUE(doc_id, version)
);

CREATE TABLE IF NOT EXISTS quote_snapshot (
    symbol        TEXT NOT NULL,
    source        TEXT NOT NULL,
    source_ts     TEXT NOT NULL,
    ingest_ts     TEXT NOT NULL,
    sequence      INTEGER NOT NULL,
    last          TEXT, open TEXT, high TEXT, low TEXT, volume INTEGER, amount TEXT,
    bid TEXT, ask TEXT,
    price_caliber TEXT NOT NULL DEFAULT 'raw',   -- raw/adjusted/unknown；unknown 禁用于成交
    is_final      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, source, source_ts, sequence)
);

CREATE TABLE IF NOT EXISTS minute_bar (
    symbol     TEXT NOT NULL,
    source     TEXT NOT NULL,
    bar_end_ts TEXT NOT NULL,      -- bar 结束时间（完成判定）
    open TEXT, high TEXT, low TEXT, close TEXT, volume INTEGER NOT NULL,
    amount TEXT, price_caliber TEXT NOT NULL DEFAULT 'raw',
    is_final INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (symbol, source, bar_end_ts)
);

CREATE TABLE IF NOT EXISTS model_context_snapshot (
    snapshot_id   TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL,
    provider_env  TEXT NOT NULL,               -- 环境变量名，非具体模型名
    model_mode    TEXT NOT NULL,               -- structured_extraction_only / llm_decision
    context_kind  TEXT NOT NULL,               -- fact_pack / document_excerpt / price_snapshot
    as_of         TEXT NOT NULL,               -- 当时时点（PIT）
    content_json  TEXT NOT NULL,               -- 不可变快照（DOC-005）
    content_hash  TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS experiment_run (
    run_id           TEXT PRIMARY KEY,
    mode             TEXT NOT NULL,            -- historical_replay / shadow_forward / live_forward
    label            TEXT NOT NULL,
    replay_interval  TEXT NOT NULL,            -- [start,end]，半开区间
    clock_mode       TEXT NOT NULL DEFAULT 'virtual',  -- TIME-001
    db_path          TEXT NOT NULL,            -- 独立库（EXP-001）
    evidence_root    TEXT NOT NULL,
    budget_cny       TEXT NOT NULL,
    llm_mode         TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'created',  -- created/running/done/failed/blocked
    worker_id        TEXT,
    created_at       TEXT NOT NULL,
    started_at       TEXT,
    finished_at      TEXT
);

CREATE TABLE IF NOT EXISTS replay_data_access (
    access_id  TEXT PRIMARY KEY,
    run_id     TEXT NOT NULL,
    actor      TEXT NOT NULL,
    dataset    TEXT NOT NULL,
    symbol     TEXT,
    as_of      TEXT NOT NULL,
    start_date TEXT,
    end_date   TEXT,
    returned   INTEGER NOT NULL DEFAULT 0,     -- 0=fail-closed 拒绝
    reason     TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS replay_leak_audit (
    leak_id    TEXT PRIMARY KEY,
    run_id     TEXT NOT NULL,
    canary_id  TEXT NOT NULL,
    path       TEXT NOT NULL,
    action     TEXT NOT NULL,                  -- blocked / degraded / fail_closed
    detail     TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS universe_snapshot (
    as_of       TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    security_type TEXT NOT NULL,
    listed      INTEGER NOT NULL DEFAULT 1,
    st_flag     INTEGER NOT NULL DEFAULT 0,
    benchmark_member TEXT,
    display_name TEXT,
    PRIMARY KEY (as_of, symbol)
);

CREATE TABLE IF NOT EXISTS candidate_list (
    list_date   TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    source      TEXT NOT NULL,                 -- manual_watch / nightly_candidate
    rank        INTEGER,
    note        TEXT,
    PRIMARY KEY (list_date, symbol, source)
);
"""

# 既有表加列（v2 时间戳体系 R4 / 关系可知期 R5）
# v8 迁移：模拟实验室合成事件与模式。
_SCHEMA_V8 = """
CREATE TABLE IF NOT EXISTS synthetic_event (
    run_id      TEXT NOT NULL,
    kind        TEXT NOT NULL,        -- rumor/halt/limit_up/limit_down/data_gap/late_data
    symbol      TEXT NOT NULL,
    visible_at  TEXT NOT NULL,        -- 虚拟释放时间
    payload_json TEXT NOT NULL DEFAULT '{}',
    released    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (run_id, kind, symbol, visible_at)
);
"""

# v9 迁移：社交检索包与传闻溯源（v3 §5.6）。
_SCHEMA_V9 = """
CREATE TABLE IF NOT EXISTS social_query_pack (
    pack_id     TEXT PRIMARY KEY,
    symbol      TEXT NOT NULL,
    terms_json  TEXT NOT NULL,
    valid_from  TEXT NOT NULL,
    valid_to    TEXT,
    version     INTEGER NOT NULL DEFAULT 1,
    reviewed_by TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rumor_case (
    case_id        TEXT PRIMARY KEY,
    symbol         TEXT,
    text           TEXT NOT NULL,
    source_url     TEXT NOT NULL DEFAULT '',
    platform       TEXT NOT NULL DEFAULT 'user_forward',
    fact_status    TEXT NOT NULL DEFAULT 'unverified',  -- unverified/confirmed/denied/disputed
    market_reaction TEXT NOT NULL DEFAULT 'none',        -- none/price/volume/price_and_volume
    reaction_evidence_ts TEXT,
    earliest_known_at TEXT NOT NULL DEFAULT '',
    origin_kind    TEXT NOT NULL DEFAULT 'user_forward',
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS platform_capability (
    platform    TEXT PRIMARY KEY,
    status      TEXT NOT NULL,      -- approved/pending_review/rejected_no_bypass
    note        TEXT NOT NULL DEFAULT '',
    reviewer    TEXT,
    reviewed_at TEXT
);
"""


# v10 迁移：P6A 策略漏斗、行情唤醒与 EntryPlan（规格 v4 §8.6.6/§22/§16）。
_SCHEMA_V10 = """
CREATE TABLE IF NOT EXISTS strategy_funnel_daily (
    day         TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    stage       TEXT NOT NULL,   -- feature_ready/setup/trigger/entry_plan/proposal/risk/order/fill/no_fill
    reason      TEXT,            -- 标准原因码（§8.6.6），成交/正常推进为 NULL
    ref_id      TEXT,            -- 关联 signal/order/fill id
    count       INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (day, symbol, strategy_id, stage, reason, ref_id)
);

CREATE TABLE IF NOT EXISTS market_wake_event (
    wake_id     TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    wake_key    TEXT NOT NULL,
    wake_reason TEXT NOT NULL,   -- SETUP_FORMED/ENTRY_ZONE_TOUCHED/SUPPORT_BROKEN/VOLUME_ANOMALY/PERIODIC_REVIEW/NO_CHANGE
    bar_ts      TEXT,
    detail      TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL,
    UNIQUE (run_id, wake_key, bar_ts)
);

CREATE TABLE IF NOT EXISTS entry_plan (
    entry_plan_id TEXT PRIMARY KEY,
    signal_id     TEXT NOT NULL,
    playbook_id   TEXT NOT NULL,
    playbook_version TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    side          TEXT NOT NULL,
    zone_lower_raw TEXT NOT NULL,
    zone_upper_raw TEXT NOT NULL,
    trigger_definition TEXT NOT NULL DEFAULT '',
    reference_price_raw TEXT NOT NULL DEFAULT '',
    invalidation_price_raw TEXT,
    valid_from    TEXT NOT NULL,
    valid_until   TEXT NOT NULL,
    order_type    TEXT NOT NULL DEFAULT 'limit',
    order_ttl_minutes INTEGER NOT NULL DEFAULT 15,
    max_chase_pct TEXT NOT NULL DEFAULT '0.002',
    price_caliber TEXT NOT NULL DEFAULT 'raw',
    feature_snapshot_hash TEXT NOT NULL DEFAULT '',
    config_hash   TEXT NOT NULL DEFAULT '',
    used          INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);
"""

# v11 迁移：分钟数据源验证（规格 v4 §4.7 / MD 系列）。
_SCHEMA_V11 = """
CREATE TABLE IF NOT EXISTS data_source_validation (
    validation_id   TEXT PRIMARY KEY,
    source_id       TEXT NOT NULL,
    adapter_version TEXT NOT NULL,
    permission_status TEXT NOT NULL,     -- granted/denied/pending
    sample_symbols  TEXT NOT NULL DEFAULT '[]',
    sample_intervals TEXT NOT NULL DEFAULT '[]',
    frequency       TEXT NOT NULL DEFAULT '',
    expected_bar_count INTEGER,
    actual_bar_count INTEGER,
    discrepancy_report TEXT NOT NULL DEFAULT '',
    timestamp_convention TEXT NOT NULL DEFAULT '',   -- bar_start/bar_end + tz
    volume_unit     TEXT NOT NULL DEFAULT '',        -- share/lot
    price_caliber   TEXT NOT NULL DEFAULT 'raw',
    adjust_factor_version TEXT NOT NULL DEFAULT '',
    available_at_semantics TEXT NOT NULL DEFAULT '',
    evidence_hash   TEXT NOT NULL DEFAULT '',
    checked_at      TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'not_tested'
                    -- not_tested/passed_fixture/passed_sample/approved_forward/approved_archive/rejected/expired
);
"""


_SCHEMA_V18 = """
CREATE TABLE IF NOT EXISTS premarket_plan (
    plan_id        TEXT PRIMARY KEY,
    plan_date      TEXT NOT NULL,
    focus_symbols  TEXT NOT NULL,          -- JSON [symbol]
    trigger_conditions TEXT NOT NULL,      -- JSON [{symbol, condition, invalid_if}]
    invalid_conditions TEXT NOT NULL,      -- JSON
    plan_note      TEXT,
    created_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS intraday_decision (
    decision_id    TEXT PRIMARY KEY,
    plan_date      TEXT NOT NULL,
    symbol         TEXT NOT NULL,
    signal_id      TEXT,
    inputs_json    TEXT NOT NULL,          -- 当时输入快照（不可变）
    action         TEXT NOT NULL,          -- observe/buy/sell/hold
    order_id       TEXT,
    created_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS postmarket_review (
    review_id      TEXT PRIMARY KEY,
    plan_date      TEXT NOT NULL,
    plan_vs_actual_json TEXT NOT NULL,     -- 盘前计划与实际信号差异
    fills_json     TEXT NOT NULL,          -- 成交/未成交/风控拒绝/费用
    account_compare_json TEXT,             -- 基准/技术-only/消息 对照
    event_followup_json  TEXT,             -- 政策/财报/公司事件后续
    infra_issues_json    TEXT,             -- 采集延迟/重复聚类/实体错误/模型成本
    user_deviation_json  TEXT,             -- 真实成交与系统建议偏离
    next_day_plan        TEXT,
    created_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_note (
    note_id        TEXT PRIMARY KEY,
    plan_date      TEXT NOT NULL,
    content        TEXT NOT NULL,
    source         TEXT NOT NULL DEFAULT 'user',   -- user / social_opinion
    created_at     TEXT NOT NULL
);
"""

_SCHEMA_V20 = """
CREATE TABLE IF NOT EXISTS style_profile (
    style_profile_id   TEXT PRIMARY KEY,
    version            INTEGER NOT NULL,
    name               TEXT NOT NULL,
    user_confirmed_at  TEXT,               -- 用户确认后才生效（STY-003）
    allowed_playbook_ids TEXT NOT NULL,    -- JSON [playbook_id]
    excluded_playbook_ids TEXT NOT NULL,   -- JSON
    max_gross_exposure   TEXT NOT NULL,    -- Decimal 字符串
    max_single_name_exposure TEXT NOT NULL,
    valid_from         TEXT NOT NULL,
    valid_to           TEXT,
    parent_version_id  TEXT,
    created_at         TEXT NOT NULL
);
"""

_SCHEMA_V21 = """
CREATE TABLE IF NOT EXISTS model_role_binding (
    binding_id TEXT PRIMARY KEY,
    role       TEXT NOT NULL,             -- cheap_worker/trader_fast/reviewer_strong
    model_env  TEXT NOT NULL,
    model_name TEXT NOT NULL,             -- 环境变量实际值（用户候选名先记待验证）
    bound_at   TEXT NOT NULL,
    revoked_at TEXT
);
"""

_SCHEMA_V22 = """
CREATE TABLE IF NOT EXISTS discovery_item (
    discovery_id        TEXT PRIMARY KEY,
    adapter_id          TEXT NOT NULL,      -- dailyhot / rsshub:<route>
    adapter_version     TEXT NOT NULL,
    route_id            TEXT NOT NULL,      -- 白名单内路由
    source_item_id      TEXT NOT NULL,
    canonical_url       TEXT,
    title               TEXT NOT NULL,
    raw_payload_hash    TEXT NOT NULL,
    source_published_at TEXT,               -- 可空（热榜常无可靠时间）
    first_seen_at       TEXT NOT NULL,
    retrieved_at        TEXT NOT NULL,
    official_event_id   TEXT,               -- 追溯到官方原文后回填
    fact_status         TEXT NOT NULL DEFAULT 'unverified',
    coverage_flags      TEXT NOT NULL DEFAULT '{}',
    UNIQUE (adapter_id, source_item_id)
);
"""

_SCHEMA_V23 = """
CREATE TABLE IF NOT EXISTS topic_watch (
    topic_id             TEXT PRIMARY KEY,
    title                TEXT NOT NULL,
    terms_json           TEXT NOT NULL,
    related_symbols_json TEXT NOT NULL DEFAULT '[]',
    status               TEXT NOT NULL DEFAULT 'active',
    priority             TEXT NOT NULL DEFAULT 'p2',
    created_at           TEXT NOT NULL
);
"""

_SCHEMA_V24 = """
CREATE TABLE IF NOT EXISTS ex_ante_thesis (
    thesis_id         TEXT PRIMARY KEY,
    decision_id       TEXT NOT NULL,
    symbol            TEXT NOT NULL,
    playbook_id       TEXT NOT NULL,
    entry_plan_id     TEXT NOT NULL,
    as_of             TEXT NOT NULL,
    thesis_statement  TEXT NOT NULL,        -- 论点
    why_now           TEXT NOT NULL,        -- 为什么是现在
    supporting_json   TEXT NOT NULL,        -- 支持证据 ID 列表
    counter_json      TEXT NOT NULL,        -- 反证 ID 列表（可为空列表）
    invalidation_json TEXT NOT NULL,        -- 失效条件（价格/事件/时间）
    hypothetical_view TEXT NOT NULL,        -- 假设已持有的审查回答（§22.9）
    position_revision TEXT NOT NULL,
    config_hash       TEXT NOT NULL,
    created_at        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decision_validity (
    decision_id     TEXT PRIMARY KEY,
    as_of           TEXT NOT NULL,
    quote_ts        TEXT NOT NULL,
    event_versions  TEXT NOT NULL,         -- JSON
    position_revision TEXT NOT NULL,
    valid_until     TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'ACTIVE',
    superseded_by   TEXT,
    rechecked_at    TEXT,                  -- 推送前复核时间（§22.10）
    created_at      TEXT NOT NULL
);
"""

_SCHEMA_V25 = """
CREATE TABLE IF NOT EXISTS position_view (
    view_id         TEXT PRIMARY KEY,
    decision_id     TEXT NOT NULL,
    flat_view       TEXT NOT NULL,      -- 空仓视角：是否仍接受新开仓
    position_view   TEXT NOT NULL,      -- 持仓视角：含费用/T+1/组合风险后是否合理
    divergence_class TEXT NOT NULL,      -- NEW_EVENT_VERSION / PRICE_INVALIDATION /
                                         -- TIME_INVALIDATION / PORTFOLIO_RISK / NO_MATERIAL_CHANGE
    flip_flag       INTEGER NOT NULL DEFAULT 0,  -- 无新证据翻转=1（DEC-003）
    created_at      TEXT NOT NULL
);
"""

_SCHEMA_V26 = """
CREATE TABLE IF NOT EXISTS market_hypothesis (
    hypothesis_id     TEXT PRIMARY KEY,
    title             TEXT NOT NULL,
    scope             TEXT NOT NULL,        -- 市场/行业/策略层
    event_type        TEXT NOT NULL,
    conditions_json   TEXT NOT NULL,        -- 条件定义（JSON）
    feature_definitions_json TEXT NOT NULL,
    label_definition_json    TEXT NOT NULL,
    lookback_window   TEXT NOT NULL,
    validation_window TEXT NOT NULL,
    sample_count      INTEGER,
    effect_size       TEXT,
    confidence_interval TEXT,
    transaction_cost_assumption TEXT,
    status            TEXT NOT NULL DEFAULT 'proposed',  -- proposed/testing/active/disabled
    valid_from        TEXT,
    valid_to          TEXT,
    last_validated_at TEXT,
    source_note       TEXT,
    owner             TEXT NOT NULL DEFAULT 'system',
    version           INTEGER NOT NULL DEFAULT 1,
    created_at        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hypothesis_validation (
    validation_id  TEXT PRIMARY KEY,
    hypothesis_id  TEXT NOT NULL,
    dataset_id     TEXT NOT NULL,          -- 验证数据集标识
    result_json    TEXT NOT NULL,
    in_sample      INTEGER NOT NULL DEFAULT 0,  -- 1=开发集内，不作有效性声明
    created_at     TEXT NOT NULL
);
"""

_SCHEMA_V27 = """
CREATE TABLE IF NOT EXISTS trader_memory (
    memory_id       TEXT PRIMARY KEY,
    memory_type     TEXT NOT NULL,      -- working|episodic|user_profile|semantic|procedural
    run_id          TEXT,             -- working/episodic 需 run 隔离；semantic 可全局
    owner_id        TEXT NOT NULL DEFAULT 'trader',
    content         TEXT NOT NULL,
    confidence_status TEXT NOT NULL DEFAULT 'unverified',
    source_ids_json TEXT NOT NULL DEFAULT '[]',
    source_hashes_json TEXT NOT NULL DEFAULT '[]',
    observed_at     TEXT,               -- 事实观察时间
    known_from      TEXT,               -- 公开可知时间（as-of 闸门）
    valid_from      TEXT,
    valid_to        TEXT,
    created_at      TEXT NOT NULL,
    created_by      TEXT NOT NULL DEFAULT 'trader',
    approval_status TEXT NOT NULL DEFAULT 'auto',  -- user_profile/procedural 需 approved
    supersedes_id   TEXT
);
"""

_SCHEMA_V27B = """
CREATE TABLE IF NOT EXISTS advisor_tiering (
    tiering_id     TEXT PRIMARY KEY,
    night_id       TEXT NOT NULL,          -- YYYY-MM-DD  nightly 批次
    candidate_json TEXT NOT NULL,          -- 原始候选（不可变快照）
    tier           TEXT NOT NULL,          -- 推荐|观察|回避
    reason         TEXT NOT NULL,
    policy_action  TEXT NOT NULL DEFAULT 'none',
    shadow         INTEGER NOT NULL DEFAULT 1,   -- 1=影子（默认关闭期全为 1）
    created_at     TEXT NOT NULL
);
"""

_SCHEMA_V29 = """
CREATE TABLE IF NOT EXISTS model_benchmark (
    benchmark_id  TEXT PRIMARY KEY,
    role          TEXT NOT NULL,        -- cheap_worker/trader_fast/reviewer_strong
    model_name    TEXT NOT NULL,
    dataset_id    TEXT NOT NULL,        -- 脱敏基准集标识
    n_samples     INTEGER NOT NULL,
    schema_pass   INTEGER NOT NULL,     -- 结构化输出通过率（%）
    evidence_fidelity REAL,             -- 证据引用忠实度 0~1
    field_error_rate REAL,              -- 关键字段错误率 0~1
    conflict_detect  REAL,              -- 冲突识别正确率 0~1
    p50_latency_s REAL, p95_latency_s REAL,
    timeout_rate  REAL,
    cost_cny      REAL,
    verdict       TEXT NOT NULL,        -- approved/rejected/pending
    created_at    TEXT NOT NULL
);
"""

_ALTER_V30 = [
    ("llm_analysis_run", "tokens_in", "INTEGER"),    # v38 token 用量统计
    ("llm_analysis_run", "tokens_out", "INTEGER"),
    ("user_note", "pinned", "INTEGER NOT NULL DEFAULT 0"),  # 便利贴置顶
]

_SCHEMA_V31 = """
CREATE TABLE IF NOT EXISTS user_watch (
    symbol     TEXT PRIMARY KEY,
    note       TEXT,
    created_at TEXT NOT NULL
);
"""

_SCHEMA_V32 = """
CREATE TABLE IF NOT EXISTS user_decision_conversation (
    msg_id          TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,      -- 默认 general；关联决策时=decision_id
    decision_id     TEXT,
    run_id          TEXT,
    user_message    TEXT NOT NULL,
    rendered_context_hash TEXT,          -- 当时上下文的哈希（审计）
    context_summary TEXT NOT NULL,       -- 给模型看的可见信息摘要（持仓/论点/简报）
    response        TEXT,
    status          TEXT NOT NULL DEFAULT 'pending',  -- pending/ok/error
    created_at      TEXT NOT NULL
);
"""

_ALTER_V19 = [
    ("document_event", "pipeline_version", "TEXT"),   # v5 ISO：处理键 = run_id+文档版本+pipeline_version
    ("document_event", "document_version", "TEXT"),   # 处理时的内容版本快照（sha256），不随原文更新追溯
]

_ALTER_V17 = [
    ("document_event", "version", "INTEGER NOT NULL DEFAULT 1"),   # §5.2 事件版本链
    ("document_event", "supersedes_event_id", "TEXT"),             # 指向上一版
    ("document_event", "status", "TEXT NOT NULL DEFAULT 'active'"),  # active/weakened/withdrawn
]

_ALTER_V16 = [
    ("official_document", "simhash", "TEXT"),   # §5.1 第3级 SimHash
]

_SCHEMA_V16 = """
CREATE TABLE IF NOT EXISTS event_cluster (
    cluster_id          TEXT PRIMARY KEY,
    canonical_event_id  TEXT NOT NULL,          -- 簇代表事件（先入为主）
    merge_reason        TEXT NOT NULL,          -- §5.1：合并理由必须留痕
    confidence          TEXT NOT NULL,          -- Decimal 字符串
    created_at          TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event_cluster_member (
    cluster_id TEXT NOT NULL,
    event_id   TEXT NOT NULL,
    PRIMARY KEY (cluster_id, event_id)
);
"""

_ALTER_V15 = [
    ("document_event", "materiality", "TEXT"),          # §5.4 关注分因子（NULL=未知，不填0/1）
    ("document_event", "relevance", "TEXT"),
    ("document_event", "novelty", "TEXT"),
    ("document_event", "materiality_reason", "TEXT"),   # 因子理由留痕
    ("document_event", "relevance_reason", "TEXT"),
    ("document_event", "novelty_reason", "TEXT"),
    ("document_event", "attention", "TEXT"),            # 无符号关注分
    ("document_event", "signed_attention", "TEXT"),
    ("document_event", "attention_computable", "INTEGER"),
    ("document_event", "attention_factors_json", "TEXT"),
    ("document_event", "attention_computed_at", "TEXT"),
]

_SCHEMA_V15 = """
CREATE TABLE IF NOT EXISTS market_confirmation (
    confirmation_id TEXT PRIMARY KEY,
    event_id        TEXT NOT NULL REFERENCES document_event(event_id),
    kind            TEXT NOT NULL,              -- price / volume / sector
    payload_json    TEXT NOT NULL,
    created_at      TEXT NOT NULL
);
"""

_ALTER_V14 = [
    ("signal", "run_id", "TEXT"),           # 信号归属实验（防跨实验串号）
    ("document_event", "run_id", "TEXT"),
]

_ALTER_V13 = [
    ("paper_order", "decision_id", "TEXT"),        # §10.6 订单必填决策引用
    ("experiment_run", "strategy_id", "TEXT"),     # §21.10 可复现清单
    ("experiment_run", "strategy_version", "TEXT"),
    ("experiment_run", "config_hash", "TEXT"),
    ("experiment_run", "code_commit", "TEXT"),
    ("experiment_run", "universe_snapshot_id", "TEXT"),
]

_ALTER_V12 = [
    ("experiment_run", "run_params", "TEXT"),   # JSON: symbols/pace/analyze/playbook/trader
]

_ALTER_V10 = [
    ("paper_order", "reject_reason", "TEXT"),
]


_ALTER_V8 = [
    ("experiment_run", "simulation_mode", "TEXT DEFAULT 'historical_pit'"),
]


_ALTER_V7 = [
    ("experiment_run", "account_id", "TEXT"),
]

_ALTER_V6 = [
    ("official_document", "raw_bytes", "INTEGER"),
    ("official_document", "text_sha256", "TEXT"),
    ("official_document", "first_seen_at", "TEXT"),
    ("official_document", "available_at", "TEXT"),     # 来源可得时间
    ("official_document", "visible_at", "TEXT"),       # 对系统可见时间
    ("official_document", "content_version_at", "TEXT"),
    ("event_link", "known_from", "TEXT"),              # 公开可知期（≠现实有效期）
    ("event_link", "known_to", "TEXT"),
]

# P5 迁移：财务事实（PIT 版本化）与关系评审所需的补充表。
# 产业链关系本体复用 v3 的 event_link（status 字段承载评审流）。
_SCHEMA_P5 = """
CREATE TABLE IF NOT EXISTS financial_fact (
    fact_id     TEXT PRIMARY KEY,
    symbol      TEXT NOT NULL,
    period      TEXT NOT NULL,                -- 报告期 YYYY-MM-DD
    metric      TEXT NOT NULL,                -- revenue / net_profit / eps ...
    value       TEXT NOT NULL,                -- Decimal 字符串；未知不得存 0
    unit        TEXT NOT NULL,
    announced_at TEXT NOT NULL,               -- 公告日（PIT 安全：按公告日生效）
    source_doc_id TEXT,                       -- 证据链；无证据不得入库
    version     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    UNIQUE(symbol, period, metric, version)
);

CREATE INDEX IF NOT EXISTS idx_fin_fact_lookup
    ON financial_fact(symbol, period, metric, version);
"""

# P4 迁移：真实成交上报（append-only）与真实持仓。
# 不提供 UPDATE/DELETE 入口——历史记录永不得修改（REAL-002）。
_SCHEMA_P4 = """
CREATE TABLE IF NOT EXISTS real_trade (
    trade_id     TEXT PRIMARY KEY,
    account_id   TEXT NOT NULL,
    symbol       TEXT NOT NULL,
    side         TEXT NOT NULL,               -- buy / sell
    quantity     INTEGER NOT NULL,
    price        TEXT NOT NULL,               -- Decimal 字符串
    amount       TEXT NOT NULL,
    fee          TEXT NOT NULL,
    traded_date  TEXT NOT NULL,               -- 成交交易日
    confirmed_at TEXT,                        -- NULL = 待确认，不得入账
    confirmed_by TEXT,
    source       TEXT NOT NULL DEFAULT 'manual_web',
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS real_position (
    account_id TEXT NOT NULL,
    symbol     TEXT NOT NULL,
    quantity   INTEGER NOT NULL,
    cost_price TEXT NOT NULL,
    acquired_date TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol, acquired_date)
);
"""

# P3 迁移（P2 阶段引入）：官方文档、事件、信号、通知 outbox、LLM 运行记录。
_SCHEMA_P3 = """
CREATE TABLE IF NOT EXISTS official_document (
    doc_id        TEXT PRIMARY KEY,
    source_id     TEXT NOT NULL,
    source_url    TEXT NOT NULL,
    sha256        TEXT NOT NULL,
    path          TEXT NOT NULL,              -- 受控运行目录内的原始证据路径
    content_type  TEXT NOT NULL,
    published_at  TEXT NOT NULL,
    title         TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    dedup_key     TEXT NOT NULL UNIQUE        -- (source_id, 标题规范化, 发布时间)
);

CREATE TABLE IF NOT EXISTS document_event (
    event_id         TEXT PRIMARY KEY,
    doc_id           TEXT NOT NULL REFERENCES official_document(doc_id),
    symbol           TEXT,                    -- 无法可靠映射时保留 NULL，不得猜
    event_type       TEXT NOT NULL,           -- policy / earnings / rumor / other
    importance       TEXT NOT NULL,           -- high / normal / low
    half_life_minutes INTEGER NOT NULL,
    title            TEXT NOT NULL,
    published_at     TEXT NOT NULL,
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_link (
    event_id        TEXT NOT NULL,
    linked_event_id TEXT NOT NULL,
    link_type       TEXT NOT NULL,            -- supply_chain / substitute / sector
    weight          TEXT NOT NULL,            -- Decimal 字符串
    status          TEXT NOT NULL DEFAULT 'review_pending',
    created_at      TEXT NOT NULL,
    PRIMARY KEY (event_id, linked_event_id, link_type)
);

CREATE TABLE IF NOT EXISTS signal (
    signal_id    TEXT PRIMARY KEY,
    event_id     TEXT NOT NULL REFERENCES document_event(event_id),
    doc_id       TEXT NOT NULL REFERENCES official_document(doc_id),
    symbol       TEXT NOT NULL,
    direction    INTEGER NOT NULL,            -- +1 / 0 / -1（已乘方向系数）
    confidence   TEXT NOT NULL,               -- Decimal 字符串，不显示为胜率
    reasoning    TEXT NOT NULL,
    model_env    TEXT NOT NULL,               -- 用的是哪个环境变量名，非具体模型名
    status       TEXT NOT NULL DEFAULT 'active',
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification (
    notif_id       TEXT PRIMARY KEY,
    channel        TEXT NOT NULL,             -- web / qq（qq 延后实现）
    title          TEXT NOT NULL,
    body           TEXT NOT NULL,
    dedup_key      TEXT NOT NULL UNIQUE,
    priority       TEXT NOT NULL,             -- p0 / p1 / p2 / p3
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending/sent/failed/canceled
    attempts       INTEGER NOT NULL DEFAULT 0,
    next_retry_at  TEXT,
    created_at     TEXT NOT NULL,
    sent_at        TEXT
);

CREATE TABLE IF NOT EXISTS llm_analysis_run (
    run_id      TEXT PRIMARY KEY,
    model_env   TEXT NOT NULL,
    purpose     TEXT NOT NULL,               -- 结构化输出校验失败也算一条记录
    input_hash  TEXT NOT NULL,
    output_json TEXT,
    cost_cny    TEXT NOT NULL DEFAULT '0',   -- Decimal 字符串
    ok          INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);
"""

# P2 迁移（P1 阶段引入）：前向模拟账户账目六表。
# 所有金额列为 TEXT，存 Decimal 的字符串形式，禁止浮点。
_SCHEMA_P2 = """
CREATE TABLE IF NOT EXISTS paper_account (
    account_id   TEXT PRIMARY KEY,
    label        TEXT NOT NULL,
    initial_cash TEXT NOT NULL,          -- Decimal 字符串
    cash         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active',
    version      INTEGER NOT NULL DEFAULT 0,   -- 乐观锁
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_order (
    order_id        TEXT PRIMARY KEY,
    client_order_id TEXT NOT NULL UNIQUE,      -- 幂等键（PT-005/PT-REC-001）
    account_id      TEXT NOT NULL,
    signal_id       TEXT,
    decision_id     TEXT,
    symbol          TEXT NOT NULL,
    side            TEXT NOT NULL,             -- buy / sell
    order_type      TEXT NOT NULL,             -- limit / market
    quantity        INTEGER NOT NULL,
    limit_price     TEXT,                      -- Decimal 字符串；市价为 NULL
    decision_ts     TEXT NOT NULL,             -- 决策时间戳（撮合不得用 <= 它的行情）
    status          TEXT NOT NULL,             -- open/partial/filled/canceled/rejected
    receive_seq     INTEGER NOT NULL,          -- 同时刻处理顺序（PT-007）
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_fill (
    fill_id      TEXT PRIMARY KEY,
    order_id     TEXT NOT NULL,
    account_id   TEXT NOT NULL,
    symbol       TEXT NOT NULL,
    side         TEXT NOT NULL,
    quantity     INTEGER NOT NULL,
    price        TEXT NOT NULL,                -- Decimal 字符串
    amount       TEXT NOT NULL,
    fee          TEXT NOT NULL,
    source_ts    TEXT NOT NULL,                -- 成交所用行情的 source_ts
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS position_lot (
    lot_id        TEXT PRIMARY KEY,
    account_id    TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    quantity      INTEGER NOT NULL,
    cost_price    TEXT NOT NULL,               -- Decimal 字符串
    acquired_date TEXT NOT NULL,               -- 买入交易日（T+1 可卖判定）
    source_order  TEXT
);

CREATE TABLE IF NOT EXISTS account_ledger (
    entry_id    TEXT PRIMARY KEY,
    account_id  TEXT NOT NULL,
    at          TEXT NOT NULL,
    kind        TEXT NOT NULL,                 -- fill_fee/fill_amount/ca_dividend/...
    amount      TEXT NOT NULL,                 -- 有符号 Decimal 字符串
    balance     TEXT NOT NULL,                 -- 该笔之后的现金余额
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS nav_snapshot (
    account_id TEXT NOT NULL,
    at         TEXT NOT NULL,
    nav        TEXT NOT NULL,
    cash       TEXT NOT NULL,
    positions_value TEXT NOT NULL,
    incomplete INTEGER NOT NULL DEFAULT 0,     -- 估值不完整标记（PT-CA-002/PT-003）
    PRIMARY KEY (account_id, at)
);
"""

# P0 迁移：运维、审计、日历、版本化证券规则、来源心跳。
# 后续阶段（P2 documents/events、P3 broker、P4 real_portfolio、P5
# fundamentals/relations）各自新增迁移版本。
_SCHEMA_P0 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS experiment_config (
    experiment_id TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    params_json   TEXT NOT NULL,           -- AssistantConfig 序列化快照
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    actor       TEXT NOT NULL,             -- user/agent/system
    action      TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS data_source (
    source_id   TEXT PRIMARY KEY,          -- 如 cninfo_sse / gov_policy
    tier        INTEGER NOT NULL,          -- L1=1 L2=2 L3=3
    base_url    TEXT NOT NULL,
    enabled     INTEGER NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS source_checkpoint (
    source_id     TEXT NOT NULL,
    checkpoint_key TEXT NOT NULL,
    value         TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (source_id, checkpoint_key)
);

CREATE TABLE IF NOT EXISTS source_heartbeat (
    source_id            TEXT PRIMARY KEY,
    last_success_at      TEXT,
    last_new_document_at TEXT,
    last_error           TEXT,
    updated_at           TEXT
);

CREATE TABLE IF NOT EXISTS trading_calendar (
    trade_date TEXT NOT NULL,              -- YYYY-MM-DD（交易所当地日期）
    market     TEXT NOT NULL,              -- cn_a / us / hk
    is_open    INTEGER NOT NULL,
    source     TEXT NOT NULL DEFAULT 'manual_fixture',
    PRIMARY KEY (trade_date, market)
);

CREATE TABLE IF NOT EXISTS instrument_rule (
    symbol     TEXT NOT NULL,
    market     TEXT NOT NULL,
    version    INTEGER NOT NULL,
    valid_from TEXT NOT NULL,              -- 生效日期（含）
    valid_to   TEXT,                       -- 失效日期（含）；NULL=当前有效
    rule_json  TEXT NOT NULL,              -- 涨跌幅/最小申报单位/T+1 或回转规则等
    source     TEXT NOT NULL DEFAULT 'manual_fixture',
    PRIMARY KEY (symbol, market, version)
);

CREATE TABLE IF NOT EXISTS system_metric (
    name       TEXT NOT NULL,
    at         TEXT NOT NULL,
    value_json TEXT NOT NULL,
    PRIMARY KEY (name, at)
);
"""


from contextvars import ContextVar

_VIRTUAL_NOW: ContextVar = ContextVar("ma_virtual_now", default=None)


def set_virtual_now(ts) -> None:
    """回放期间把虚拟时间设为时间戳来源（影响 utcnow）。

    前向/生产代码不得调用。实验结束必须 clear_virtual_now()。
    """
    _VIRTUAL_NOW.set(ts)


def clear_virtual_now() -> None:
    _VIRTUAL_NOW.set(None)


def utcnow() -> str:
    virtual = _VIRTUAL_NOW.get()
    if virtual is not None:
        return virtual
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def open_db(path: Path) -> sqlite3.Connection:
    """打开（必要时创建）assistant.db，启用 WAL 与外键。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    return conn


def _apply_alters(conn: sqlite3.Connection, alters: list) -> None:
    """幂等加列：重复运行不报错。"""
    for table, column, decl in alters:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def migrate(conn: sqlite3.Connection) -> None:
    """按版本应用迁移；幂等，可重复调用。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    current = int(row[0])
    if current < 1:
        conn.executescript(_SCHEMA_P0)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (1, utcnow()),
        )
        current = 1
    if current < 2:
        conn.executescript(_SCHEMA_P2)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (2, utcnow()),
        )
        current = 2
    if current < 3:
        conn.executescript(_SCHEMA_P3)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (3, utcnow()),
        )
        current = 3
    if current < 4:
        conn.executescript(_SCHEMA_P4)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (4, utcnow()),
        )
        current = 4
    if current < 5:
        conn.executescript(_SCHEMA_P5)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (5, utcnow()),
        )
        current = 5
    if current < 6:
        conn.executescript(_SCHEMA_V6)
        _apply_alters(conn, _ALTER_V6)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (6, utcnow()),
        )
        current = 6
    if current < 7:
        _apply_alters(conn, _ALTER_V7)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (7, utcnow()),
        )
        current = 7
    if current < 8:
        conn.executescript(_SCHEMA_V8)
        _apply_alters(conn, _ALTER_V8)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (8, utcnow()),
        )
        current = 8
    if current < 9:
        conn.executescript(_SCHEMA_V9)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (9, utcnow()),
        )
        current = 9
    if current < 10:
        conn.executescript(_SCHEMA_V10)
        _apply_alters(conn, _ALTER_V10)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (10, utcnow()),
        )
        current = 10
    if current < 11:
        conn.executescript(_SCHEMA_V11)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (11, utcnow()),
        )
        current = 11
    if current < 12:
        _apply_alters(conn, _ALTER_V12)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (12, utcnow()),
        )
        current = 12
    if current < 13:
        _apply_alters(conn, _ALTER_V13)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (13, utcnow()),
        )
        current = 13
    if current < 14:
        _apply_alters(conn, _ALTER_V14)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (14, utcnow()),
        )
        current = 14
    if current < 15:
        _apply_alters(conn, _ALTER_V15)
        conn.executescript(_SCHEMA_V15)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (15, utcnow()),
        )
        current = 15
    if current < 16:
        _apply_alters(conn, _ALTER_V16)
        conn.executescript(_SCHEMA_V16)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (16, utcnow()),
        )
        current = 16
    if current < 17:
        _apply_alters(conn, _ALTER_V17)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (17, utcnow()),
        )
        current = 17
    if current < 18:
        conn.executescript(_SCHEMA_V18)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (18, utcnow()),
        )
        current = 18
    if current < 19:
        _apply_alters(conn, _ALTER_V19)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (19, utcnow()),
        )
        current = 19
    if current < 20:
        conn.executescript(_SCHEMA_V20)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (20, utcnow()),
        )
        current = 20
    if current < 21:
        conn.executescript(_SCHEMA_V21)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (21, utcnow()),
        )
        current = 21
    if current < 22:
        conn.executescript(_SCHEMA_V22)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (22, utcnow()),
        )
        current = 22
    if current < 23:
        conn.executescript(_SCHEMA_V23)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (23, utcnow()),
        )
        current = 23
    if current < 24:
        conn.executescript(_SCHEMA_V24)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (24, utcnow()),
        )
        current = 24
    if current < 25:
        conn.executescript(_SCHEMA_V25)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (25, utcnow()),
        )
        current = 25
    if current < 26:
        conn.executescript(_SCHEMA_V26)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (26, utcnow()),
        )
        current = 26
    if current < 27:
        conn.executescript(_SCHEMA_V27)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (27, utcnow()),
        )
        current = 27
    if current < 28:
        conn.executescript(_SCHEMA_V27B)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (28, utcnow()),
        )
        current = 28
    if current < 29:
        conn.executescript(_SCHEMA_V29)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (29, utcnow()),
        )
        current = 29
    if current < 30:
        _apply_alters(conn, _ALTER_V30)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (30, utcnow()),
        )
        current = 30
    if current < 31:
        conn.executescript(_SCHEMA_V31)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (31, utcnow()),
        )
        current = 31
    if current < 32:
        conn.executescript(_SCHEMA_V32)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (32, utcnow()),
        )
        current = 32
    conn.commit()


def audit(
    conn: sqlite3.Connection,
    action: str,
    actor: str = "system",
    detail: Optional[dict[str, Any]] = None,
) -> None:
    """写审计日志（append-only，无更新/删除入口）。

    v54：撞 locked 重试 3 次（2s 间隔）。仍失败则降级——写 stderr 供
    journald 捕获后继续执行。2026-12-07 collect 崩溃链教训：audit 抛异常
    会让采集进程退出进重启循环；审计可事后从事务纪律审计补定位，
    服务死亡造成的采集空窗代价更大。
    """
    payload = (utcnow(), actor, action,
               json.dumps(detail or {}, ensure_ascii=False))
    for attempt in range(3):
        try:
            conn.execute(
                "INSERT INTO audit_log(at, actor, action, detail_json)"
                " VALUES (?, ?, ?, ?)", payload)
            conn.commit()
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == 2:
                break
            time.sleep(2)
    print(f"[audit-degraded] {action} actor={actor} "
          f"detail={json.dumps(detail or {}, ensure_ascii=False)[:200]}",
          file=sys.stderr)


def record_metric(conn: sqlite3.Connection, name: str, value: dict[str, Any]) -> None:
    """指标快照按 (name, at) 幂等：同秒重复写入直接覆盖（回放快速连跑会撞秒）。"""
    conn.execute(
        "INSERT OR REPLACE INTO system_metric(name, at, value_json) VALUES (?, ?, ?)",
        (name, utcnow(), json.dumps(value, ensure_ascii=False)),
    )
    conn.commit()


def insert_calendar_day(
    conn: sqlite3.Connection, trade_date: str, market: str, is_open: bool, source: str
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO trading_calendar(trade_date, market, is_open, source) "
        "VALUES (?, ?, ?, ?)",
        (trade_date, market, 1 if is_open else 0, source),
    )
    conn.commit()


def is_trading_day(conn: sqlite3.Connection, trade_date: str, market: str) -> Optional[bool]:
    """查询交易日历；无记录返回 None（调用方必须 fail-closed，不得猜）。"""
    row = conn.execute(
        "SELECT is_open FROM trading_calendar WHERE trade_date = ? AND market = ?",
        (trade_date, market),
    ).fetchone()
    if row is None:
        return None
    return bool(row["is_open"])


def get_instrument_rule(
    conn: sqlite3.Connection, symbol: str, market: str, on_date: str
) -> Optional[dict[str, Any]]:
    """取某日期点上有效的证券规则版本；无有效版本返回 None。

    ETF 等品种不得与股票共用硬编码规则——调用方拿到 rule_json 自行
    判断；未知规则禁止新订单。
    """
    row = conn.execute(
        "SELECT rule_json FROM instrument_rule "
        "WHERE symbol = ? AND market = ? AND valid_from <= ? "
        "AND (valid_to IS NULL OR valid_to >= ?) "
        "ORDER BY version DESC LIMIT 1",
        (symbol, market, on_date, on_date),
    ).fetchone()
    if row is None:
        return None
    return json.loads(row["rule_json"])


__all__ = [
    "SCHEMA_VERSION",
    "open_db",
    "migrate",
    "audit",
    "record_metric",
    "insert_calendar_day",
    "is_trading_day",
    "get_instrument_rule",
    "utcnow",
]
