"""候选热加载（v123）：forward 观察池的盘前增量刷新。

real_bar_source 的 source() 闭包引用调用方传入的 symbols list 对象——
in-place append 即生效、无需重启（消灭"候选重启才生效"硬阻塞，preopen 切分前提）。"""
from datetime import datetime, timedelta


def candidate_hot_reload(conn, symbols: list, state: dict, now_iso: str) -> int:
    """9:00 后把当日候选清单并入观察池。按日幂等；重启当日自动补并。返回新并入数。"""
    try:
        local = (datetime.fromisoformat(now_iso.replace("Z", "+00:00"))
                 + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return 0
    day, hm = local[:10], local[11:16]
    if state.get("day") == day or hm < "09:00":
        return 0
    rows = conn.execute(
        "SELECT DISTINCT symbol FROM candidate_list WHERE source IN"
        " ('nightly_screen','intel_signal','issue_watch')"
        " AND list_date=?", (day,)).fetchall()
    added = 0
    for r in rows:
        s6 = (r["symbol"] or "")[:6]
        if s6 and s6 not in symbols:
            symbols.append(s6)
            added += 1
    if added:
        print(f"[hot-reload] 候选并入观察池 +{added}（共 {len(symbols)} 只）")
    state["day"] = day
    return added
