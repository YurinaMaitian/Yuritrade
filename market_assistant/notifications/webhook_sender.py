"""QQ webhook sender：POST 到本地官方 QQ 机器人 webhook（loopback 部署）。

用户在腾讯云服务器上自部署 QQ 官方机器人，暴露一个本地 HTTP 接口
（如 http://127.0.0.1:8081/qq/push）接收推送；本 sender 把 outbox
消息 POST 过去。走 loopback 不暴露公网，符合"完整部署在同一台机器"的假设。

环境变量：
    QQ_WEBHOOK_URL  默认 http://127.0.0.1:8081/qq/push
    QQ_WEBHOOK_TOKEN 可选，设置后作为 Bearer 头
"""

from __future__ import annotations

import json
import os
import urllib.request


def make_webhook_sender(url: str | None = None,
                        token: str | None = None) -> "callable":
    _url = url or os.environ.get("QQ_WEBHOOK_URL", "http://127.0.0.1:8081/qq/push")
    _token = token if token is not None else os.environ.get("QQ_WEBHOOK_TOKEN", "")

    def sender(title: str, body: str) -> bool:
        payload = json.dumps({"title": title, "body": body},
                             ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            _url, data=payload,
            headers={"Content-Type": "application/json; charset=utf-8"})
        if _token:
            req.add_header("Authorization", f"Bearer {_token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status == 200
        except Exception:
            return False
    return sender
