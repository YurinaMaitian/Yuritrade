"""QQ 冒烟 v5（v139.5）：主动消息=不带 msg_id/msg_seq（官方定义）。
失败对照：40034105=用户关了"允许主动消息"或机器人无主动权限（群设置里开"主动发言"）；
40011000=payload 里还混着 msg_seq 等被动字段（本脚本不会）；11294=未加好友/不同群。"""
import json, os, sys, time, urllib.request


def _post(url, payload, token=None):
    h = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        h["Authorization"] = "QQBot " + token
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode(),
                                 headers=h)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def main():
    app, sec = os.environ.get("QQ_APP_ID", ""), os.environ.get("QQ_APP_SECRET", "")
    if not (app and sec):
        print("缺 QQ_APP_ID/SECRET"); return 1
    code, tok = _post("https://bots.qq.com/app/getAppAccessToken",
                      {"appId": app, "clientSecret": sec})
    token = (tok or {}).get("access_token")
    if not token:
        print("[FAIL] token：", code, tok); return 1
    print("[OK ] token 获取成功")
    wl = (os.environ.get("QQ_WHITELIST_OPENIDS", "").split(",")[0].strip()
          or os.environ.get("QQ_TARGET_OPENID", ""))
    targets = [("users", wl, "白名单用户"),
               ("groups", os.environ.get("QQ_OPS_OPENID", ""), "ops 群"),
               ("groups", os.environ.get("QQ_STRATEGY_OPENID", ""), "strategy 群")]
    fails = 0
    for path, oid, name in targets:
        if not oid:
            print("[SKIP]", name); continue
        payload = {"content": "【冒烟】Yuritrade 主动消息测试 → " + name, "msg_type": 0}
        code, resp = _post("https://api.sgroup.qq.com/v2/%s/%s/messages" % (path, oid),
                           payload, token)
        ok = code == 200
        print("[%s] %s：HTTP %s %s" % ("OK " if ok else "FAIL", name, code,
                                       json.dumps(resp, ensure_ascii=False)[:180]))
        fails += 0 if ok else 1
    print("诊断：40034105=主动消息权限/用户在客户端关闭了允许主动｜11294=未加好友或不同群｜"
          "40011000=payload 混了被动字段")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
