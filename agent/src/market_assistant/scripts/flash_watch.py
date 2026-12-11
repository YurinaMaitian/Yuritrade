"""FLASH_ALERT 常驻 watcher（v165）：分钟级扫描重大快讯直推。

独立于 qq_outbox_worker——发现层轮询挂 worker 是 ~5min 级，直推要快得多。
部署：systemd 服务六要素（OPS §7），ExecStart=venv/bin/python -m src.market_assistant.scripts.flash_watch
环境：MARKET_ASSISTANT_DB（同 qq_outbox_worker）；FLASH_WATCH_INTERVAL 默认 60s。
"""
from __future__ import annotations

import os
import socket
import sys
import time
from pathlib import Path

socket.setdefaulttimeout(15)


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    import src.market_assistant.db as ma_db
    from src.market_assistant import flash_alert

    db = Path(os.environ["MARKET_ASSISTANT_DB"])
    interval = float(os.environ.get("FLASH_WATCH_INTERVAL", "60"))
    conn = ma_db.open_db(db)
    print(f"[flash-watch] 启动 db={db} interval={interval}s", flush=True)
    try:
        while True:
            try:
                r = flash_alert.scan(conn)
                if r["evaluated"]:
                    print(f"[flash-watch] {r}", flush=True)
                # v211 RAPID_CONTEXT：异步补充解读（LLM 失败只审计，不阻塞直推主循环）
                try:
                    from src.market_assistant import rapid_context as _rc
                    rc_r = _rc.run_once(conn)
                    if rc_r.get("processed") or rc_r.get("failed"):
                        print(f"[flash-watch] rapid_context {rc_r}", flush=True)
                except Exception as e:
                    print(f"[flash-watch] rc error: {e!r}", flush=True)
            except Exception as e:
                print(f"[flash-watch] error: {e!r}", flush=True)
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
