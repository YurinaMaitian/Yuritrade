"""R2-步骤1：TRACE-001 矩阵自检 + 配置 v2 对齐 + 迁移 v6。"""
import importlib.util
import json
from pathlib import Path
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.config import AssistantConfig, ConfigError

MATRIX_PATH = Path(__file__).resolve().parents[3] / "src" / "market_assistant" / "TRACE_MATRIX.json"   # v236.4：深度+2（.parent.parent 系漏网，单行/方括号双扫描皆不见）


@pytest.fixture
def conn(tmp_path: Path):
    c = ma_db.open_db(tmp_path / "assistant.db")
    yield c
    c.close()


# ---- TRACE-001：矩阵合法、完整、可追溯到真实测试函数 ----
def test_trace_matrix_valid():
    data = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))
    assert data["version"] == "v4"
    for e in data["entries"]:
        assert e["coverage"] in ("full", "partial", "none", "manual")
        assert e["status"] in ("pass", "pending")
        if e["status"] == "pass":
            assert e["coverage"] in ("full", "partial", "manual")


def test_trace_covers_v1_ids():
    data = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))
    ids = {e["id"] for e in data["entries"]}
    v1_ids = {"SMK-001","SEC-001","EV-001","EV-002","EV-003","EV-004","EV-005",
              "POL-001","POL-002","POL-003","FIN-001","FIN-002","FIN-003","FIN-004",
              "VOL-001","VOL-002","VOL-003","SIG-001","SIG-002","SIG-003",
              "PT-001","PT-002","PT-003","PT-004","PT-005","PT-006","PT-007",
              "PT-T1-001","PT-T1-002","PT-T1-003","PT-FEE-001","PT-FEE-002",
              "PT-CA-001","PT-CA-002","PT-REC-001","PT-REC-002",
              "REAL-001","REAL-002","REAL-003","REAL-004","REAL-005",
              "REL-001","REL-002","REL-003","WEB-001","WEB-002",
              "OPS-001","OPS-002","OPS-003","OPS-004"}
    assert v1_ids <= ids


def test_trace_v2_ids_pending():
    data = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))
    by_id = {e["id"]: e for e in data["entries"]}
    # v4 新增 ID 必须全部 pending（抽查代表 + 总数平衡由 summary 保证）
    for eid in ["WEB-004","AGT-009","AGT-010","ORCH-008",
                "MD-002","MD-008","WEB-005","TRACE-002"]:
        assert by_id[eid]["status"] == "pending"
        assert by_id[eid]["status"] == "pending"


def test_trace_test_functions_exist():
    """矩阵引用的每个测试函数必须真实存在于对应测试文件。"""
    data = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))
    tests_dir = Path(__file__).resolve().parents[1]   # v236.5：分域后套件跨目录，rglob 全树定位
    for e in data["entries"]:
        if not e["tests"]:
            continue
        if not e["suite"].startswith("test_"):   # 前端/手工条目无对应测试文件
            continue
        hits = sorted(tests_dir.rglob(f"{e['suite']}.py"))
        assert hits, f"矩阵套件 {e['suite']} 无对应测试文件"
        spec = importlib.util.spec_from_file_location(e["suite"], hits[0])
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for fn in e["tests"]:
            assert callable(getattr(mod, fn, None)), f"{e['id']} -> {e['suite']}::{fn} 不存在"


# ---- 配置 v2 对齐 ----
def test_config_v2_universe_fields():
    u = AssistantConfig().universe
    assert u.manual_watch_max_stocks == 30
    assert u.manual_watch_max_etfs == 5
    assert u.official_metadata_scope == ["stock", "etf", "market_index"]
    assert u.nightly_candidate_limit == 50
    assert u.dynamic_quote_pool_enabled is True
    assert u.candidate_list_is_order_list is True


def test_config_v2_replay_defaults():
    r = AssistantConfig().replay
    assert r.llm_mode == "structured_extraction_only"   # 默认且唯一无标注模式
    assert r.replay_trading_days_per_run == 22
    assert r.replay_batch_runs == 6
    assert r.replay_max_parallel_runs == 2
    assert r.replay_mode_label == "historical_replay"
    assert r.llm_decision_mode_label == "training_contamination_risk"


def test_config_v2_scope_validation():
    with pytest.raises(Exception):
        AssistantConfig(universe={"official_metadata_scope": ["stock", "crypto"]})


# ---- 迁移 v6 ----
def test_migration_v6_tables(conn):
    assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == ma_db.SCHEMA_VERSION
    for t in ["evidence_file", "document_content_version", "quote_snapshot",
              "minute_bar", "model_context_snapshot", "experiment_run",
              "replay_data_access", "replay_leak_audit", "universe_snapshot",
              "candidate_list"]:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                            (t,)).fetchone() is not None


def test_migration_v6_columns(conn):
    od = {r["name"] for r in conn.execute("PRAGMA table_info(official_document)")}
    assert {"raw_bytes", "text_sha256", "first_seen_at", "available_at",
            "visible_at", "content_version_at"} <= od
    el = {r["name"] for r in conn.execute("PRAGMA table_info(event_link)")}
    assert {"known_from", "known_to"} <= el
    ma_db.migrate(conn)   # 幂等
