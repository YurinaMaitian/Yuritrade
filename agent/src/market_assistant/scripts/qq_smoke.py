"""QQ 通道冒烟 v2（v139.1）：裸 REST 直发，逐目标打印 HTTP 状态与错误体——
FAIL 时输出里的 code/message 就是答案。用法（服务器 venv，先 source .env）：
    venv/bin/python -m agent.src.market_assistant.scripts.qq_smoke"""
import json
import os
import sys
import time
import urllib.request


def _post(url, payload, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "QQBot " + token
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except Exception:
            return e.code, {"raw": e.read().decode("utf-8", "ignore")[:200]}


def main():
    app = os.environ.get("QQ_APP_ID", "")
    sec = os.environ.get("QQ_APP_SECRET", "")
    if not (app and sec):
        print("缺少 QQ_APP_ID / QQ_APP_SECRET（先 source .env）")
        return 1
    code, tok = _post("https://bots.qq.com/app/getAppAccessToken",
                      {"appId": app, "clientSecret": sec})
    token = (tok or {}).get("access_token")
    if not token:
        print("[FAIL] 取 token：HTTP %s %s（检查 appId/secret，重置后要用新值）" % (code, tok))
        return 1
    print("[OK ] token 获取成功")
    wl = (os.environ.get("QQ_WHITELIST_OPENIDS", "").split(",")[0].strip()
          or os.environ.get("QQ_TARGET_OPENID", ""))
    targets = [
        ("/v2/users/%s/messages", wl, "user", "白名单用户"),
        ("/v2/groups/%s/messages", os.environ.get("QQ_OPS_OPENID", ""), "group", "ops 群"),
        ("/v2/groups/%s/messages", os.environ.get("QQ_STRATEGY_OPENID", ""), "group", "strategy 群"),
    ]
    fails = 0
    for tpl, oid, tt, name in targets:
        if not oid:
            print("[SKIP] %s：未配置 openid" % name)
            continue
        text = "【冒烟】Yuritrade 通道测试 → " + name
        content = json.dumps([{"type": "text", "data": {"text": text}}])
        body = {"content": content, "msg_type": 0, "msg_id": str(int(time.time() * 1000))}
        if tt == "user":
            body["msg_seq"] = 1
        url = "https://api.sgroup.qq.com" + (tpl % oid)
        code, resp = _post(url, body, token)
        ok = code in (200, 201)
        print("[%s] %s：HTTP %s %s" % ("OK " if ok else "FAIL", name, code,
                                       json.dumps(resp, ensure_ascii=False)[:220]))
        fails += 0 if ok else 1
    print("诊断：401/40029=secret 错或 token 过期｜11294=对方未加好友/不同群｜"
          "11251/11253=群未拉机器人或未发言｜100006/100008=内容或权限问题")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
