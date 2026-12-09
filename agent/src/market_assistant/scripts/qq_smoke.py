"""QQ 推送通道冒烟（v139）：token 获取 → 白名单用户/ops群/strategy群 各发一条。

用法（服务器，venv）：
    cd ~/yuritrade && set -a && source .env && set +a
    venv/bin/python -m agent.src.market_assistant.scripts.qq_smoke
退出码：0=全部成功；1=有失败（按输出修：openid 错/机器人未发布/群未拉入）。
注意：QQ_TARGET_TYPE 环境变量在冒烟里不沿用——强制逐目标测试三个端点。"""
import os
import sys

from ..notifications.qq_openapi_sender import make_qq_openapi_sender


def main() -> int:
    app = os.environ.get("QQ_APP_ID", "")
    sec = os.environ.get("QQ_APP_SECRET", "")
    if not (app and sec):
        print("缺少 QQ_APP_ID / QQ_APP_SECRET（先 source .env）")
        return 1
    wl = (os.environ.get("QQ_WHITELIST_OPENIDS", "").split(",")[0].strip()
          or os.environ.get("QQ_TARGET_OPENID", ""))
    targets = [("user", wl, "白名单用户"),
               ("group", os.environ.get("QQ_OPS_OPENID", ""), "ops 群"),
               ("group", os.environ.get("QQ_STRATEGY_OPENID", ""), "strategy 群")]
    fails = 0
    for tt, oid, name in targets:
        if not oid:
            print(f"[SKIP] {name}：未配置 openid")
            continue
        ok = make_qq_openapi_sender(app, sec, oid, tt)(
            "【冒烟】Yuritrade 推送通道测试", f"target={name} time=now")
        print(f"[{'OK ' if ok else 'FAIL'}] {name} ({tt}:{oid[:10]}…)")
        fails += 0 if ok else 1
    if fails == 0:
        print("全部通道 OK——outbox 推送链路可放心启用")
    else:
        print("有失败：检查 openid 是否正确 / 机器人是否已发布 / 群是否拉入机器人并发言过")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
