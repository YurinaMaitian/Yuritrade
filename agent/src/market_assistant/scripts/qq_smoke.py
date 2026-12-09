"""QQ 通道冒烟 v3（v139.2）：裸 REST 但**逐字节镜像生产发送器**的 payload
（无 msg_id——生产就不带，带了反被判无效；HTTP 状态+错误体全打印）。
诊断：11294=对方未加好友/不同群；401=secret；40034024=别带 msg_id。"""
import json
import os
import sys
import time
import urllib.request


def _post(url, payload, token=None):
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = "QQBot " + token
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except Exception:
            return e.code, {"raw": " unreadable"}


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
        print("[FAIL] token：HTTP %s %s" % (code, tok))
        return 1
    print("[OK ] token 获取成功")
    wl = (os.environ.get("QQ_WHITELIST_OPENIDS", "").split(",")[0].strip()
          or os.environ.get("QQ_TARGET_OPENID", ""))
    targets = [
        ("users", wl, "白名单用户"),
        ("groups", os.environ.get("QQ_OPS_OPENID", ""), "ops 群"),
        ("groups", os.environ.get("QQ_STRATEGY_OPENID", ""), "strategy 群"),
    ]
    fails = 0
    for path, oid, name in targets:
        if not oid:
            print("[SKIP] %s：未配置 openid" % name)
            continue
        payload = {"content": "【冒烟】Yuritrade 通道测试 → " + name,
                   "msg_type": 0,
                   "msg_seq": int(time.time() * 1000)}   # 与生产发送器一致
        code, resp = _post("https://api.sgroup.qq.com/v2/%s/%s/messages" % (path, oid),
                           payload, token)
        ok = code == 200
        print("[%s] %s：HTTP %s %s" % ("OK " if ok else "FAIL", name, code,
                                       json.dumps(resp, ensure_ascii=False)[:200]))
        fails += 0 if ok else 1
    print("诊断：11294=对方未加机器人好友或不在同群（去 QQ 加好友/拉群发言）｜"
          "401=secret 错｜11251/11253=群未拉机器人")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
