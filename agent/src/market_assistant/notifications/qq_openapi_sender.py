"""QQ 官方机器人 OpenAPI sender（主动推送，无需回调在线）。

官方 QQ 机器人（q.qq.com）推送方向是"我们调它的 API"，不是"它推我们"：
- 获取 app token：POST /app/getAppAccessToken  （appId + clientSecret）
- 发消息：POST /v2/users/{openid}/messages（C2C）或 /v2/groups/{group_openid}/messages（群）

因此 YuriBot 显示"离线（服务不可用）"只影响**收消息**（成交上报等需
回调在线），**推送不受影响**——新建专用机器人也不是必须的，但如果
要收成交上报，新机器人 + 保证回调地址可达即可（一个账户 5 个额度）。

环境变量：
    QQ_APP_ID / QQ_APP_SECRET   机器人凭据（q.qq.com 开发设置）
    QQ_TARGET_OPENID            目标 user openid 或 group openid
    QQ_TARGET_TYPE              user（默认）| group
    QQ_API_BASE                 默认 https://api.sgroup.qq.com
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request

_API = "https://api.sgroup.qq.com"


class _TokenCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._token = None
        self._exp = 0.0

    def get(self, app_id: str, secret: str, api_base: str) -> str:
        with self._lock:
            if self._token and time.time() < self._exp - 60:
                return self._token
            payload = json.dumps({"appId": app_id,
                                  "clientSecret": secret}).encode()
            req = urllib.request.Request(
                f"{api_base}/app/getAppAccessToken", data=payload,
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as r:
                out = json.loads(r.read())
            self._token = out["access_token"]
            self._exp = time.time() + float(out.get("expires_in", 7200))
            return self._token


_cache = _TokenCache()


def make_qq_openapi_sender(app_id: str | None = None, secret: str | None = None,
                           openid: str | None = None,
                           target_type: str | None = None,
                           api_base: str | None = None):
    _app = app_id or os.environ.get("QQ_APP_ID", "")
    _sec = secret or os.environ.get("QQ_APP_SECRET", "")
    _oid = openid or os.environ.get("QQ_TARGET_OPENID", "")
    _tt = (target_type or os.environ.get("QQ_TARGET_TYPE", "user")).lower()
    _base = api_base or os.environ.get("QQ_API_BASE", _API)
    path = "groups" if _tt == "group" else "users"

    def sender(title: str, body: str) -> bool:
        if not (_app and _sec and _oid):
            return False
        content = f"{title}\n{body}" if body else title
        # v139.5：主动消息=不带 msg_id（官方定义）——且不带 msg_seq！
        # msg_seq 是"与 msg_id 联合使用"的被动字段，主动消息带它会 40011000 请求数据异常
        msg = {"content": content, "msg_type": 0}
        # 有缓存的真实 msg_id 则升级为主动+序号（被动回复，60min 窗口，不占主动配额）
        try:
            from ..db import open_db as _odb
            from pathlib import Path as _P
            import os as _os
            _db = _os.environ.get("MA_DB", "/home/minds/yuritrade-data/assistant.db")
            _c = _odb(_P(_db))
            _row = _c.execute("SELECT value_json FROM system_metric WHERE name=?",
                              (f"qq_msg_id:{_oid}",)).fetchone()
            _c.close()
            if _row:
                msg["msg_id"] = json.loads(_row[0] or "{}").get("msg_id", "")
                if msg["msg_id"]:
                    msg["msg_seq"] = int(time.time() * 1000) % 100000
        except Exception:
            pass
        data = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        try:
            token = _cache.get(_app, _sec, _base)
            req = urllib.request.Request(
                f"{_base}/v2/{path}/{_oid}/messages", data=data,
                headers={"Content-Type": "application/json; charset=utf-8",
                         "Authorization": f"QQBot {token}"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status == 200
        except Exception as exc:
            try:
                sender.last_error = str(exc)[:200]   # v145：发送失败留错误体
            except Exception:
                pass
            return False
    return sender
