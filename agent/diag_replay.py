"""实验诊断（可指定库）。用法：
python diag_replay.py [D:\path\to\assistant.db]
不传则读 MARKET_ASSISTANT_DB 环境变量，再默认回放库路径。
"""
import os
import sqlite3
import sys

if len(sys.argv) > 1:
    path = sys.argv[1]
else:
    path = os.environ.get("MARKET_ASSISTANT_DB", r"D:\replay\run-001\assistant-replay.db")
print(f"reading: {path}")
c = sqlite3.connect(path)
c.row_factory = sqlite3.Row

print("== 信号（按时间倒序 20 条）==")
for r in c.execute(
    "SELECT s.status, s.direction, s.symbol, substr(s.reasoning,1,90) AS rr,"
    " s.created_at, d.source_id FROM signal s"
    " JOIN official_document d ON s.doc_id=d.doc_id"
    " ORDER BY s.created_at DESC LIMIT 20"):
    print(dict(r))

print()
print("== LLM 运行统计 ==")
for r in c.execute("SELECT purpose, ok, COUNT(*) AS n FROM llm_analysis_run GROUP BY purpose, ok"):
    print(dict(r))

print()
print("== 订单（按账户）==")
for r in c.execute("SELECT account_id, COUNT(*) AS n, GROUP_CONCAT(DISTINCT status) AS statuses"
                   " FROM paper_order GROUP BY account_id"):
    print(dict(r))

print()
print("== 最近实验 ==")
for r in c.execute("SELECT substr(run_id,1,8) AS rid, label, status, account_id,"
                   " simulation_mode, created_at FROM experiment_run ORDER BY created_at DESC LIMIT 6"):
    print(dict(r))

print()
print("== 合成事件 ==")
for r in c.execute("SELECT kind, symbol, visible_at, released FROM synthetic_event ORDER BY visible_at"):
    print(dict(r))
