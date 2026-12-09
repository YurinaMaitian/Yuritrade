"""QQ 冒烟 v4（v139.3）：带真实 msg_id 发送。先有人跟机器人说话（私聊发一条/
群里@或发言），后端回调缓存 msg_id 后，本脚本才能发成功。"""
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


def _cached_msg_id(oid):
    import sqlite3
    db = os.environ.get("MA_DB", "/home/minds/yuritrade-data/assistant.db")
    try:
        c = sqlite3.connect(db)
        row = c.execute("SELECT value_json FROM system_metric WHERE name=?",
                        (f"qq_msg_id:{oid}",)).fetchone()
        c.close()
        return json.loads(row[0]).get("msg_id") if row else None
    except Exception:
        return None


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
        mid = _cached_msg_id(oid)
        if not mid:
            print("[SKIP] %s：无缓存 msg_id——先在 QQ 私聊机器人/群里发言，"
                  "等 /qq/callback 缓存后再测" % name)
            continue
        payload = {"content": "【冒烟】Yuritrade → " + name, "msg_type": 0,
                   "msg_seq": int(time.time() * 1000), "msg_id": mid}
        code, resp = _post("https://api.sgroup.qq.com/v2/%s/%s/messages" % (path, oid),
                           payload, token)
        ok = code == 200
        print("[%s] %s：HTTP %s %s" % ("OK " if ok else "FAIL", name, code,
                                       json.dumps(resp, ensure_ascii=False)[:180]))
        fails += 0 if ok else 1
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
