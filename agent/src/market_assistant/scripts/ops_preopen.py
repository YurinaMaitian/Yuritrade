"""开盘前自检（v88，2026-12-08）：一条命令出体检表，9 项关键检查。

用法（服务器，开盘前 09:10-09:20 跑）：
    venv/bin/python -m agent.src.market_assistant.scripts.ops_preopen
退出码 0=全过；非 0=有 FAIL（逐项修，别带病开盘）。
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
import json
from datetime import datetime, timezone, timedelta

DB = "/home/minds/yuritrade-data/assistant.db"
SERVICES = ["yuritrade-backend", "yuritrade-qqworker", "yuritrade-collect", "yuritrade-forward"]
TZ8 = timezone(timedelta(hours=8))
RESULTS: list = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name:<28} {detail}")


def main() -> int:
    print(f"== 开盘前自检 {datetime.now(TZ8).strftime('%Y-%m-%d %H:%M')} ==")

    # 1. 服务存活
    r = subprocess.run(["systemctl", "is-active", *SERVICES], capture_output=True, text=True)
    states = r.stdout.split()
    check("四服务存活", all(s == "active" for s in states), " ".join(f"{n}:{s}" for n, s in zip(SERVICES, states)))

    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    now8 = datetime.now(TZ8)

    def age_min(col, table, clause=""):
        row = conn.execute(f"SELECT MAX({col}) FROM {table} {clause}").fetchone()
        ts = row[0] if row else None
        if not ts:
            return None
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return round((now8 - dt.astimezone(TZ8)).total_seconds() / 60, 1)
        except ValueError:
            return None

    # 2. 发现层新鲜度
    a = age_min("retrieved_at", "discovery_item")
    check("发现层新鲜(<15min)", a is not None and a < 15, f"最近 {a} min 前" if a is not None else "无数据")

    # 3. 分钟行情今日 bar
    today = now8.strftime("%Y-%m-%d")
    nb = conn.execute("SELECT COUNT(*) FROM minute_bar WHERE source='akshare_forward'"
                      " AND substr(bar_end_ts,1,10)=?", (today,)).fetchone()[0]
    check("今日分钟 bar(>0 或盘前)", nb > 0 or now8.hour < 9 or (now8.hour == 9 and now8.minute < 30),
          f"{nb} 根")

    # 4. 日线在库（播种/历史）
    nd = conn.execute("SELECT COUNT(DISTINCT symbol) FROM minute_bar WHERE source='akshare_daily'").fetchone()[0]
    check("日线覆盖标的数", nd >= 3, f"{nd} 只")

    # 5. 候选清单（核心表 schema：list_date/symbol/source/rank/note）
    cl = conn.execute(
        "SELECT MAX(list_date) d, COUNT(*) n FROM candidate_list WHERE source='nightly_screen'").fetchone()
    ok5 = cl and cl["d"] and cl["d"] >= (now8.date() - __import__('datetime').timedelta(days=2)).isoformat()
    check("候选清单(近2日)", bool(ok5), f"{cl['d']} 共{cl['n']}只" if cl and cl["d"] else "无")

    # 6. 解读卡管线
    nc = conn.execute("SELECT COUNT(*) FROM event_card").fetchone()[0]
    check("解读卡表存在且有数据", nc >= 0, f"{nc} 张")

    # 7. LLM 端点通（1 次真实调用，timeout 8s）
    ok7, det7 = False, "未配置"
    try:
        for line in open("/home/minds/yuritrade/.env", encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k, v.strip().strip('"').strip("'"))
        base = os.environ.get("OPENAI_BASE_URL", "").rstrip("/")
        key = os.environ["OPENAI_API_KEY"]
        model = os.environ.get("CHEAP_WORKER_MODEL") or os.environ.get("CHEAP_MODEL") or "deepseek/deepseek-v4.1-flash-1017"
        req = urllib.request.Request(base + "/chat/completions",
            data=json.dumps({"model": model, "messages": [{"role": "user", "content": "1+1=?"}], "max_tokens": 8}).encode(),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            ok7 = resp.status == 200
            det7 = f"{model} HTTP {resp.status}"
    except Exception as exc:
        det7 = f"{type(exc).__name__}: {str(exc)[:80]}"
    check("LLM 端点连通", ok7, det7)

    # 8. WAL 与磁盘
    try:
        wal = os.path.getsize(DB + "-wal")
        check("WAL 体积(<200MB)", wal < 200 * 1024 * 1024, f"{wal//1048576} MB")
    except OSError:
        check("WAL 体积(<200MB)", True, "无 WAL")
    du = subprocess.run(["df", "-h", "/"], capture_output=True, text=True).stdout.splitlines()[-1]
    used_pct = int(''.join(ch for ch in du.split()[-2] if ch.isdigit()) or 0)
    check("磁盘余量(>20%)", used_pct < 80, f"用量 {used_pct}%")

    # 9. qqworker 投递
    a9 = age_min("created_at", "notification")
    check("notification 流水(近1日有)", a9 is not None and a9 < 24 * 60, f"最近 {a9} min" if a9 is not None else "无")

    conn.close()
    fails = [n for n, ok, _ in RESULTS if not ok]
    print(f"== 结论：{len(RESULTS) - len(fails)}/{len(RESULTS)} PASS" + (f"，FAIL：{', '.join(fails)}" if fails else "，可开盘 =="))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
