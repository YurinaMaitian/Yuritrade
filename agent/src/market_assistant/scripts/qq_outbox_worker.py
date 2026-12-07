"""QQ outbox 常驻 worker（§14.2 / OPS-002）。

周期：dispatch 一轮 → sleep(interval) → 循环。QQ 不可用时消息留在
outbox 按指数退避重试，不丢、不重复（dedup_key 已在入队时合并）。
退出：Ctrl+C 或收到 SIGTERM。
"""

from __future__ import annotations
import socket

socket.setdefaulttimeout(15)   # v64：发现层宿主进程的 TCP 兜底——
                                 # em/ths/dailyhot 任一连接级 hang 都会冻住轮询
                                 # （v63 只加了 forward，qqworker 遗漏 = 复发根源）

import os
import sys
import time
from pathlib import Path


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    import src.market_assistant.db as ma_db
    from src.market_assistant.notifications.outbox import Dispatcher

    db = Path(os.environ["MARKET_ASSISTANT_DB"])
    conn = ma_db.open_db(db)
    dispatcher = Dispatcher(conn)
    # 接线优先级：QQ_WEBHOOK_URL 设置 → webhook sender（本地官方机器人）；
    # 否则若 attach_qq_sender 已注入 Vibe 通道实例则用之；
    # 都未接线时消息冻结 pending 不丢（§14.2）。
    if os.environ.get("QQ_APP_ID"):            # 官方 QQ 机器人 OpenAPI（主动推送）
        from src.market_assistant.notifications.qq_openapi_sender import make_qq_openapi_sender
        # 单群兼容：只设 QQ_TARGET_OPENID → 全部走 qq
        if os.environ.get("QQ_TARGET_OPENID"):
            dispatcher.senders["qq"] = make_qq_openapi_sender()
        # 双群：QQ_OPS_OPENID（运维群·全量）/ QQ_STRATEGY_OPENID（策略群·可行动+P0/P1）
        ops_id = os.environ.get("QQ_OPS_OPENID")
        stg_id = os.environ.get("QQ_STRATEGY_OPENID")
        if ops_id:
            dispatcher.senders["qq:ops"] = make_qq_openapi_sender(openid=ops_id)
        if stg_id:
            dispatcher.senders["qq:strategy"] = make_qq_openapi_sender(openid=stg_id)
        print(f"[qq-worker] OpenAPI 通道: qq={bool(os.environ.get('QQ_TARGET_OPENID'))}"
              f" ops={bool(ops_id)} strategy={bool(stg_id)}")
    elif os.environ.get("QQ_WEBHOOK_URL"):
        from src.market_assistant.notifications.webhook_sender import make_webhook_sender
        dispatcher.senders["qq"] = make_webhook_sender()
        print(f"[qq-worker] webhook sender -> {os.environ['QQ_WEBHOOK_URL']}")
    interval = float(os.environ.get("QQ_OUTBOX_INTERVAL", "5"))
    print(f"[qq-worker] outbox 轮询启动：db={db} interval={interval}s"
          f" senders={sorted(dispatcher.senders)}")
    loop_i = 0
    try:
        while True:
            r = dispatcher.dispatch_pending()
            if r.sent or r.failed:
                print(f"[qq-worker] sent={r.sent} failed={r.failed}"
                      f" deferred={r.deferred}")
            loop_i += 1
            if loop_i % 10 == 0:      # v41：发现层轮询挂进 worker（~5min/次）
                try:
                    from src.market_assistant.l2_flash import poll_flash
                    from src.market_assistant.discovery import fetch_discovery
                    stats = poll_flash(conn)
                    dh = fetch_discovery(conn)
                    print(f"[qq-worker] flash={stats} dailyhot={dh}")
                except Exception as _e:
                    print(f"[qq-worker] discovery poll error: {_e}")
            time.sleep(interval)
    except KeyboardInterrupt:
        print("[qq-worker] 退出")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
