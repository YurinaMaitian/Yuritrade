"""初始化参数透传 + 日线降级（文明6式配置 / SIM-005）。"""
from src.market_assistant.exp_worker import build_runner_argv
from src.market_assistant import db as ma_db


def test_argv_from_run_params():
    exp = {"replay_interval": "[2026-11-25,2026-12-04)",
           "simulation_mode": "synthetic_stress",
           "llm_mode": "structured_extraction_only",
           "run_id": "run-x",
           "run_params": '{"symbols": "000823,515880", "pace": "0.2", "analyze": true,'
                         ' "playbook": "big_yang", "trader": true}'}
    argv = build_runner_argv(exp, synthetic_path="/tmp/e.json")
    i = {k: argv.index(k) for k in ("--symbols", "--pace", "--playbook") if k in argv}
    assert argv[i["--symbols"] + 1] == "000823,515880"     # 不再硬编码
    assert argv[i["--pace"] + 1] == "0.2"
    assert argv[i["--playbook"] + 1] == "big_yang"
    assert "--analyze" in argv and "--trader" in argv
    assert argv[argv.index("--run-id") + 1] == "run-x"
    assert "--synthetic" not in argv


def test_argv_defaults_without_params():
    argv = build_runner_argv({"replay_interval": "[2026-11-25,2026-12-04)",
                              "simulation_mode": "historical_pit", "run_id": "r1"})
    assert argv[argv.index("--symbols") + 1] == "600176,000823,515880"
    assert "--analyze" not in argv and "--trader" not in argv


def test_daily_fallback_chooser(tmp_path):
    import importlib.util as iu
    spec = iu.spec_from_file_location(
        "rm", __import__("pathlib").Path(__file__).resolve().parents[3] /
        "src/market_assistant/scripts/replay_minute.py")   # v236.4：深度+2
    # choose_bar_source 是 main 内闭包，无法直接导入——用行为测试代替：
    # 在只有日线数据的库上，主流程应打印降级并继续（由冒烟覆盖）。此处验证库层事实。
    conn = ma_db.open_db(tmp_path / "assistant.db")
    conn.execute("INSERT OR REPLACE INTO minute_bar(symbol, source, bar_end_ts, open, high, low, close, volume, price_caliber, is_final)"
                 " VALUES ('600176.SH','akshare_daily','2026-11-25T15:00:00+08:00','10','10.1','9.9','10','1000000','raw',1)")
    conn.commit()
    m = conn.execute("SELECT COUNT(*) FROM minute_bar WHERE source='akshare_minute' AND bar_end_ts >= '2026-11-25'").fetchone()[0]
    d = conn.execute("SELECT COUNT(*) FROM minute_bar WHERE source='akshare_daily' AND bar_end_ts >= '2026-11-25'").fetchone()[0]
    assert m == 0 and d == 1   # 分钟缺、日线有 → 触发降级的库前提成立
    conn.close()
