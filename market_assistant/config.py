"""可校验配置加载（规格第 17 节）。

所有默认参数集中在此，不允许散落硬编码。模型名通过环境变量注入，
本模块只保存环境变量名，不保存具体模型名。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

ENV_CONFIG_PATH = "MARKET_ASSISTANT_CONFIG"

_MODE_VALUES = ("research_only",)


class ConfigError(ValueError):
    """配置不合法（含安全边界违反）。"""


class LiveTradingConfigError(ConfigError):
    """尝试开启真实交易或真实券商连接器——永远 fail-closed。"""


# ---------------------------------------------------------------------------
# 分节模型
# ---------------------------------------------------------------------------


class UniverseConfig(BaseModel):
    """标的池（v2 §17.1）：手动关注 + 夜间候选，清单只决定研究优先级。"""

    manual_watch_max_stocks: int = Field(default=30, ge=1, le=100)
    manual_watch_max_etfs: int = Field(default=5, ge=1, le=20)
    symbols_file: Optional[str] = None
    benchmark: Optional[str] = None
    official_metadata_scope: list[str] = Field(
        default_factory=lambda: ["stock", "etf", "market_index"])
    nightly_candidate_limit: int = Field(default=50, ge=1, le=200)
    dynamic_quote_pool_enabled: bool = True
    candidate_list_is_order_list: bool = True   # v2：清单≠买卖指令

    @field_validator("official_metadata_scope")
    @classmethod
    def _scope_valid(cls, v: list[str]) -> list[str]:
        allowed = {"stock", "etf", "market_index", "bond", "fund"}
        bad = set(v) - allowed
        if bad:
            raise ConfigError(f"official_metadata_scope 含非法值: {bad}")
        return v


class AttentionConfig(BaseModel):
    """关注分（§5.4）：只用于排序；来源权重仅为研究配置。

    买入不得由关注分阈值单独触发；缺因子=不可计算，不自动填默认值。
    """

    source_trust_weights: dict[int, str] = Field(
        default_factory=lambda: {1: "1.0", 2: "0.6", 3: "0.2"})  # L1/L2/L3
    require_factor_reasons: bool = True     # materiality/relevance/novelty 理由留痕

    @field_validator("source_trust_weights")
    @classmethod
    def _weights_unit(cls, v: dict[int, str]) -> dict[int, str]:
        from decimal import Decimal
        for tier, w in v.items():
            if int(tier) not in (1, 2, 3):
                raise ConfigError(f"来源分级仅允许 1/2/3: {tier}")
            if not (Decimal("0") <= Decimal(str(w)) <= Decimal("1")):
                raise ConfigError(f"source_trust 权重须 ∈ [0,1]: tier={tier} w={w}")
        return v

    def trust_weights(self) -> dict[int, "Decimal"]:
        from decimal import Decimal
        return {int(k): Decimal(str(v)) for k, v in self.source_trust_weights.items()}


class MarketWatcherConfig(BaseModel):
    """行情独立唤醒（v4 §17/§22）：无公告也能驱动决策。"""

    completed_bar_only: bool = True
    active_pool_bar_minutes: int = 1
    trader_review_interval_minutes: int = 5
    full_market_intraday_llm_scan: bool = False
    llm_on_no_material_change: bool = False
    no_change_status: str = "NO_CHANGE"
    stale_quote_blocks_new_orders: bool = True
    risk_review_priority: Literal["before_new_buy"] = "before_new_buy"


class PriceActionPlaybooksConfig(BaseModel):
    ma20_is_global_buy_gate: bool = False     # v4 指令 #11：禁止隐含统一门
    parameters_are_development_seed: bool = True
    big_yang_default_anchor: Literal["low"] = "low"
    big_yang_confirmation_sessions: int = Field(default=3, ge=1)
    annual_line_sessions: int = 250
    monthly_partial_bar_as_final: bool = False
    support_break_execution: str = "next_tradable_after_signal"
    daily_profit_target_enabled: bool = False   # TECH-019：禁止频率/收益任务
    daily_trade_quota_enabled: bool = False


class TraderAgentConfig(BaseModel):
    role: Literal["research_only"] = "research_only"
    require_registered_playbook: bool = True
    require_valid_signal: bool = True
    require_system_entry_plan: bool = True
    numeric_entry_zone_editable_by_llm: bool = False
    direct_order_write_allowed: bool = False
    real_order_write_allowed: bool = False
    store_rendered_messages: bool = True
    store_decision_context: bool = True
    missing_actual_prompt_status: str = "NOT_TESTED"


class SimulationLabConfig(BaseModel):
    """模拟实验室（v3 §17）：三模式共用完整管线。"""

    default_mode: Literal["historical_pit", "forward_paper", "synthetic_stress"] = "historical_pit"
    modes: list[str] = ["historical_pit", "forward_paper", "synthetic_stress"]
    share_full_pipeline_across_modes: bool = True
    historical_real_qq_delivery: bool = False
    scorecard_required: bool = True
    allow_return_to_hide_failed_dimension: bool = False


class ReplayConfig(BaseModel):
    """回放（v2 §17.2）。structured_extraction_only 为默认且唯一无标注模式。"""

    enabled: bool = False
    llm_mode: Literal["structured_extraction_only", "llm_decision"] = "structured_extraction_only"
    replay_trading_days_per_run: int = Field(default=22, ge=1)
    replay_batch_runs: int = Field(default=6, ge=1)
    replay_max_parallel_runs: int = Field(default=2, ge=1)
    replay_mode_label: str = "historical_replay"
    llm_decision_mode_label: str = "training_contamination_risk"
    analysis_delay_model_version: str = "v1"
    replay_time_display: Literal["both", "virtual_only", "wall_only"] = "both"


class StorageConfig(BaseModel):
    driver: Literal["sqlite_wal"] = "sqlite_wal"
    database: str = "assistant.db"
    official_raw_retention_days: int = Field(default=365, ge=1)
    media_raw_retention_days: int = Field(default=30, ge=1)
    quote_snapshot_retention_days: int = Field(default=7, ge=1)
    minute_bar_retention_days: int = Field(default=365, ge=1)
    audit_log_retention_days: int = Field(default=365, ge=1)


class CollectionConfig(BaseModel):
    official_active_interval_seconds: int = Field(default=30, ge=5)
    official_quiet_interval_seconds: int = Field(default=300, ge=15)
    ir_active_interval_seconds: int = Field(default=60, ge=15)
    normal_watch_quote_interval_seconds: int = Field(default=15, ge=5)
    active_event_quote_interval_seconds: int = Field(default=5, ge=1)
    minute_bar_minutes: int = Field(default=1, ge=1)
    respect_source_limits: bool = True
    bypass_access_controls: bool = False

    @field_validator("bypass_access_controls")
    @classmethod
    def _never_bypass(cls, v: bool) -> bool:
        if v:
            raise ConfigError("bypass_access_controls 必须为 false（规格 4.2/22）")
        return v


class AlertsConfig(BaseModel):
    official_raw_before_llm: bool = True
    raw_internal_p95_target_seconds: float = Field(default=5.0, gt=0)
    cheap_analysis_p95_target_seconds: float = Field(default=30.0, gt=0)
    p0_p1_immediate: bool = True
    p2_digest: bool = True
    p3_immediate: bool = False


class LlmConfig(BaseModel):
    cheap_model_env: str = "CHEAP_MODEL"
    strong_model_env: str = "STRONG_MODEL"
    strong_model_in_hot_path: bool = False
    structured_output_required: bool = True
    cache_by_content_prompt_model: bool = True
    cheap_max_output_tokens: int = Field(default=1200, ge=1)
    thinking_enabled: bool = False   # 思维链模型开关（.env: CHEAP_MODEL_THINKING=1）；见 reasoning_caps
    strong_max_output_tokens: int = Field(default=4000, ge=1)
    daily_budget_cny: float = Field(default=20.0, gt=0)
    budget_exceeded_action: Literal["rules_only_and_alert"] = "rules_only_and_alert"
    store_immutable_context_snapshot: bool = True  # v2 DOC-005：input_hash 不足单独成立


class PolicyConfig(BaseModel):
    alert_priority: Literal["high", "normal", "low"] = "high"
    direction_multiplier: float = Field(default=1.0, ge=0.0, le=1.0)
    stronger_reaction_hypothesis: str = "H-POL-001"
    hypothesis_can_change_trading_score: bool = False


class AttentionHalfLifeMinutes(BaseModel):
    rumor: int = Field(default=60, ge=1)
    breaking_company: int = Field(default=240, ge=1)
    policy: int = Field(default=4320, ge=1)
    earnings: int = Field(default=7200, ge=1)


class PaperConfig(BaseModel):
    initial_cash: float = Field(default=100000.0, gt=0)
    single_order_target_nav_pct: float = Field(default=0.05, gt=0, le=1)
    single_name_max_nav_pct: float = Field(default=0.10, gt=0, le=1)
    industry_max_nav_pct: float = Field(default=0.25, gt=0, le=1)
    gross_exposure_max_nav_pct: float = Field(default=0.50, gt=0, le=1)
    daily_new_buy_max_nav_pct: float = Field(default=0.15, gt=0, le=1)
    reference_risk_budget_per_trade_nav_pct: float = Field(default=0.005, gt=0, le=1)
    max_order_volume_ratio: float = Field(default=0.05, gt=0, le=1)
    order_type: Literal["limit"] = "limit"
    order_ttl_minutes: int = Field(default=15, ge=1)
    max_chase_distance_atr: float = Field(default=0.5, gt=0)
    allow_averaging_down: bool = False
    same_event_same_symbol_new_entries: int = Field(default=1, ge=1)
    aggressive_account_enabled: bool = False
    commission_rate: float = Field(default=0.0003, ge=0)
    minimum_commission_per_order: float = Field(default=5.0, ge=0)
    minimum_commission_scope: Literal["per_order"] = "per_order"
    sell_additional_cost_rate: float = Field(default=0.0005, ge=0)
    slippage_bps_per_side: float = Field(default=10.0, ge=0)
    fee_model_version: str = "research_default_v1"


class RealPortfolioConfig(BaseModel):
    require_confirmation: bool = True
    append_only: bool = True
    require_qq_allowlist: bool = True
    t1_available_quantity_required: bool = True


class RelationsConfig(BaseModel):
    hot_path_llm: bool = False
    max_hops: int = Field(default=2, ge=1, le=3)
    new_relation_requires_review: bool = True
    export_markdown_snapshot: bool = True


class ForwardEvaluationConfig(BaseModel):
    minimum_trading_days_before_review: int = Field(default=60, ge=1)
    minimum_independent_events_before_review: int = Field(default=100, ge=1)
    extend_if_regime_or_sample_insufficient: bool = True
    promote_based_on_return_alone: bool = False


class OperationsConfig(BaseModel):
    disk_warn_pct: int = Field(default=70, ge=1, le=100)
    disk_stop_nonessential_pct: int = Field(default=80, ge=1, le=100)
    disk_fail_closed_pct: int = Field(default=85, ge=1, le=100)
    app_memory_review_threshold_mib: int = Field(default=700, ge=100)
    daily_backup: bool = True

    @model_validator(mode="after")
    def _disk_thresholds_ordered(self) -> "OperationsConfig":
        if not (
            self.disk_warn_pct < self.disk_stop_nonessential_pct < self.disk_fail_closed_pct
        ):
            raise ConfigError("磁盘阈值必须满足 warn < stop < fail_closed")
        return self


class AssistantConfig(BaseModel):
    """顶层配置（规格 17 节）。默认值即实验冻结值，运行中修改须新建实验版本。"""

    mode: Literal["research_only"] = "research_only"
    live_trading_enabled: bool = False
    live_broker_connectors_enabled: bool = False

    universe: UniverseConfig = Field(default_factory=UniverseConfig)
    replay: ReplayConfig = Field(default_factory=ReplayConfig)
    simulation_lab: SimulationLabConfig = Field(default_factory=SimulationLabConfig)
    market_watcher: MarketWatcherConfig = Field(default_factory=MarketWatcherConfig)
    price_action_playbooks: PriceActionPlaybooksConfig = Field(default_factory=PriceActionPlaybooksConfig)
    trader_agent: TraderAgentConfig = Field(default_factory=TraderAgentConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    collection: CollectionConfig = Field(default_factory=CollectionConfig)
    alerts: AlertsConfig = Field(default_factory=AlertsConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    attention_half_life_minutes: AttentionHalfLifeMinutes = Field(
        default_factory=AttentionHalfLifeMinutes
    )
    attention: AttentionConfig = Field(default_factory=AttentionConfig)
    paper: PaperConfig = Field(default_factory=PaperConfig)
    real_portfolio: RealPortfolioConfig = Field(default_factory=RealPortfolioConfig)
    relations: RelationsConfig = Field(default_factory=RelationsConfig)
    forward_evaluation: ForwardEvaluationConfig = Field(default_factory=ForwardEvaluationConfig)
    operations: OperationsConfig = Field(default_factory=OperationsConfig)

    @field_validator("live_trading_enabled", "live_broker_connectors_enabled")
    @classmethod
    def _live_always_closed(cls, v: bool) -> bool:
        if v:
            raise LiveTradingConfigError(
                "真实交易/真实券商连接器永远禁用（规格安全边界 SEC-001）；"
                "本系统不接受任何开启方式，包括配置、API 与工具调用。"
            )
        return v

    @model_validator(mode="after")
    def _research_only_gate(self) -> "AssistantConfig":
        if self.mode not in _MODE_VALUES:
            raise LiveTradingConfigError(f"mode 仅允许 {_MODE_VALUES}（当前版本）")
        return self


# ---------------------------------------------------------------------------
# 加载
# ---------------------------------------------------------------------------


def default_config_path() -> Path:
    """配置查找顺序：环境变量 > 运行时根目录 market_assistant.yaml。"""
    env = os.environ.get(ENV_CONFIG_PATH)
    if env:
        return Path(env)
    return Path.home() / ".vibe-trading" / "market_assistant.yaml"


def load_config(path: Optional[Path] = None) -> AssistantConfig:
    """从 YAML 加载配置；文件不存在时返回冻结默认值。

    环境变量覆盖（.env 经 python-dotenv 进入 os.environ）：
    - CHEAP_MODEL_THINKING=1/true → llm.thinking_enabled=True（思维链模型）
    """
    cfg_path = path or default_config_path()
    cfg = AssistantConfig()
    if cfg_path.exists():
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ConfigError(f"{cfg_path}: 顶层必须是 YAML mapping")
        cfg = AssistantConfig.model_validate(raw)
    import os
    if os.environ.get("CHEAP_MODEL_THINKING", "").lower() in ("1", "true", "yes"):
        cfg.llm.thinking_enabled = True
    _mt = os.environ.get("CHEAP_MODEL_MAX_TOKENS")
    if _mt and _mt.isdigit():
        cfg.llm.cheap_max_output_tokens = int(_mt)
    return cfg


def reasoning_caps(cfg: AssistantConfig) -> tuple[int, int]:
    """(reasoning 字段上限, 总输出上限)。思维链模型的思维过程不计入
    max_output_tokens，可以要更完整的分析；无思维链模型必须省着说。"""
    if cfg.llm.thinking_enabled:
        return 300, 1200
    return 100, 400


def validate_proposal(raw_yaml: str) -> list[str]:
    """校验一段 YAML 提案，返回错误列表（空列表 = 通过）。

    SEC-001 的"配置入口"测试使用本函数/对应 API：任何尝试开启真实
    交易的提案都在这里被拦下。
    """
    try:
        raw = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        return [f"YAML 解析失败: {exc}"]
    if raw is None:
        return []
    if not isinstance(raw, dict):
        return ["顶层必须是 YAML mapping"]
    try:
        AssistantConfig.model_validate(raw)
    except Exception as exc:  # pydantic ValidationError
        return [str(exc)]
    return []
