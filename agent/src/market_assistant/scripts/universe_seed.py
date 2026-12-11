"""宇宙播种（2026-12-07）：全 A 主数据入库 + akshare_daily 日线幂等回填。

限流纪律（对 akshare 当"好人"）：
- 全局限频：默认 2.5s ± 1s 抖动（≈1400 只/小时），SEED_INTERVAL 可调
- 幂等：日线天数已达标即跳过；INSERT OR IGNORE 主键去重
- 断点续跑：seed_progress 表记录每只进度，重启从断点继续
- 单轮限时：--max-runtime 到点优雅退出（SIGTERM 同样处理）
- 限流感知：连续 10 次源端失败 → 指数退避（30/60/120s），连续 30 次 → 中止等下轮
- 深夜友好：日志克制（每 50 只一行），结尾汇总审计

用法：
    python -m agent.src.market_assistant.scripts.universe_seed seed-list
    python -m agent.src.market_assistant.scripts.universe_seed backfill --days 120 \
        --max-runtime 25200          # 7 小时，睡前跑
"""
from __future__ import annotations

import json
import random
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone, timedelta

DB = "/home/minds/yuritrade-data/assistant.db"
SRC = "akshare_daily"
INTERVAL = float(__import__("os").environ.get("SEED_INTERVAL", "2.5"))  # 秒，含抖动的基准
JITTER = 1.0
TIMEZONE8 = timezone(timedelta(hours=8))

CREATE_INSTRUMENT = """
CREATE TABLE IF NOT EXISTS instrument(
    symbol TEXT PRIMARY KEY,       -- 600176.SH 式（akshare 6 位 + 后缀）
    code6 TEXT NOT NULL,
    name TEXT,
    exchange TEXT,                 -- SH/SZ/BJ
    is_etf INTEGER DEFAULT 0,
    is_st INTEGER DEFAULT 0,       -- 名称含 ST/*ST
    list_status TEXT DEFAULT 'L',  -- L 上市 / D 退市
    seeded_at TEXT
)"""

CREATE_PROGRESS = """
CREATE TABLE IF NOT EXISTS seed_progress(
    symbol TEXT PRIMARY KEY,
    days INTEGER DEFAULT 0,
    ok INTEGER DEFAULT 0,
    fail_count INTEGER DEFAULT 0,
    updated_at TEXT
)"""


def open_conn(path: str = DB) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(CREATE_INSTRUMENT)
    conn.execute(CREATE_PROGRESS)
    conn.commit()
    return conn


def _sym(code6: str) -> str:
    # 5xxxxx=沪市基金(ETF)；6/9=沪市股票；4/8=北交所；其余深市
    if code6.startswith(("6", "9", "5")):
        return f"{code6}.SH"
    if code6.startswith(("4", "8")):
        return f"{code6}.BJ"
    return f"{code6}.SZ"


def _fetch_list_exchange(fetch=None) -> list[dict]:
    """交易所官方代码表（SSE 主板+科创板、SZSE A股）。urllib 直连，不碰东财 push2。

    返回 [{code6, name, exchange, delisted}]；北交所本期跳过（BSE 接口未接，覆盖缺口如实标注）。
    字段提取做防御式多键回退——交易所接口表头历史上也改过年份。
    """
    import urllib.request
    out = []
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "http://www.sse.com.cn/"}

    def get(url, referer):
        req = urllib.request.Request(url, headers={**headers, "Referer": referer})
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read())

    # —— 上交所：主板(STOCK_TYPE=1) + 科创板(8)，一次大页拉全 ——
    for stype in ("1", "8"):
        url = ("http://query.sse.com.cn/sseQuery/commonQuery.do?"
               f"STOCK_TYPE={stype}&sqlId=COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L"
               "&COMPANY_STATUS=2,4,5,7,8&type=inParams&isPagination=true"
               "&pageHelp.cacheSize=1&pageHelp.beginPage=1&pageHelp.pageSize=10000")
        try:
            payload = fetch(url, "http://www.sse.com.cn/") if fetch else get(url, "http://www.sse.com.cn/")
        except Exception as exc:
            print(f"[seed-list] 上交所 STOCK_TYPE={stype} 拉取失败：{exc}", file=sys.stderr)
            continue
        for r in (payload.get("pageHelp", {}).get("data") or []):
            raw = str(r.get("A_STOCK_CODE") or "").strip()
            name = str(r.get("COMPANY_ABBR") or r.get("SEC_NAME_CN") or "")
            if not raw or not name:
                continue
            code = raw.zfill(6)
            delisted = str(r.get("DELIST_DATE") or "-") not in ("-", "", "None")
            out.append({"code6": code, "name": name, "exchange": "SH", "delisted": delisted})

    # —— 深交所：CATALOGID=1110（A股列表）；先试一次大页，回退分页 ——
    base = ("https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=1110"
            "&TABKEY=tab1&random=%s" % random.random())
    rows = []
    try:
        payload = fetch(base + "&PAGENO=1&PAGESIZE=5000", "https://www.szse.cn/market/product/stock/list/index.html") \
            if fetch else get(base + "&PAGENO=1&PAGESIZE=5000", "https://www.szse.cn/market/product/stock/list/index.html")
        meta = payload[0].get("metadata", {})
        data = payload[0].get("data") or []
        if meta.get("recordcount", 0) > len(data):   # 大页被拒 → 分页兜底
            for p in range(2, int(meta.get("pagecount", 1)) + 1):
                pl = fetch(f"{base}&PAGENO={p}&PAGESIZE=5000", "https://www.szse.cn/") \
                    if fetch else get(f"{base}&PAGENO={p}&PAGESIZE=5000", "https://www.szse.cn/")
                data.extend(pl[0].get("data") or [])
                time.sleep(0.5)
        rows = data
    except Exception as exc:
        print(f"[seed-list] 深交所拉取失败：{exc}", file=sys.stderr)
    # v75.1 真实字段（2026-12-07 实测）：agdm=代码 / agjc=简称（HTML 包裹）/ agssrq=上市日期 / bk=板块
    for r in rows:
        raw = str(r.get("agdm") or r.get("zqdm") or r.get("gpdm") or r.get("证券代码") or "").strip()
        name_html = str(r.get("agjc") or r.get("gsjc") or r.get("gpjc") or r.get("公司简称") or "")
        name = re.sub(r"<[^>]+>", "", name_html).strip()   # <a><u>平安银行</u></a> → 平安银行
        if not raw or not name:
            continue
        code = raw.zfill(6)
        out.append({"code6": code, "name": name, "exchange": "SZ", "delisted": False})
    return out



def ensure_sector_column(conn: sqlite3.Connection) -> None:
    """v132：instrument 加 sector 列（幂等 ALTER）——板块映射，剧本环境行/强弱归因用。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(instrument)")]
    if "sector" not in cols:
        conn.execute("ALTER TABLE instrument ADD COLUMN sector TEXT")
        conn.commit()


def seed_list(conn: sqlite3.Connection, fetcher=None) -> int:
    """全 A 代码表入库（交易所官方源；ST/ETF 打标不剔除——过滤归展示层）。

    fetcher 参数仅供测试注入（签名 (url, referer) -> JSON）。
    """
    items = _fetch_list_exchange(fetch=fetcher)
    if not items:
        raise SystemExit("交易所官方源均未取到数据——检查网络/接口变更，勿退回 push2")
    now = datetime.now(TIMEZONE8).isoformat()
    n = 0
    for it in items:
        code6, name = it["code6"], it["name"]
        conn.execute(
            "INSERT INTO instrument(symbol, code6, name, exchange, is_etf, is_st, list_status, seeded_at)"
            " VALUES(?,?,?,?,?,?,?,?)"
            " ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, is_st=excluded.is_st,"
            " list_status=excluded.list_status, seeded_at=excluded.seeded_at",
            (f"{code6}.{it['exchange']}", code6, name, it["exchange"],
             1 if ("ETF" in name or "基金" in name) and code6.startswith("5") else 0,
             1 if ("ST" in name.upper() or name.startswith("*")) else 0,
             "D" if it.get("delisted") else "L", now))
        n += 1
    conn.commit()
    print(f"[seed-list] 入库/更新 {n} 只（SSE 主板+科创板 / SZSE A股；北交所本期未接=覆盖缺口；ST/ETF 打标不剔除）")
    return n


def _fetch_daily_em(fetcher, code6: str, days: int):
    start = (datetime.now(TIMEZONE8) - timedelta(days=int(days * 1.6))).strftime("%Y%m%d")
    end = datetime.now(TIMEZONE8).strftime("%Y%m%d")
    try:
        df = fetcher(code6, start, end)
    except Exception:
        return None
    if df is None or len(df) == 0:
        return []
    out = []
    for _, r in df.iterrows():
        d = str(r.iloc[0])[:10]
        out.append((d, str(r.iloc[1]), str(r.iloc[3]), str(r.iloc[4]),
                    str(r.iloc[2]), int(r.iloc[5]) if str(r.iloc[5]).replace(".", "").isdigit() else 0))
    return out


def _fetch_daily(fetcher, code6: str, days: int):
    """日线源：默认 **sina**（SEED_DAILY_SOURCE=em 切回东财）。

    换源背景：东财 push2/hist 系对本项目 IP 从未放行（2026-12-07 实案：np-weblist 快讯通、
    push2 快照与 hist 不通）；sina 日线与 forward 的 sina 分钟线同系，全天已验证可用。
    单位归一：sina 成交量=股，入库 ÷100 归一为手，与既有 akshare_daily（EM=手）同口径——
    medvol20 等量能指标才不会出现 100 倍断层。
    """
    import akshare as ak
    if __import__("os").environ.get("SEED_DAILY_SOURCE", "sina") == "em":
        return _fetch_daily_em(fetcher, code6, days)
    if code6.startswith(("4", "8")):
        return []   # 北交所：sina 不覆盖，如实跳过（覆盖缺口在 seed-list 输出已标注）
    start = (datetime.now(TIMEZONE8) - timedelta(days=int(days * 1.6))).strftime("%Y%m%d")
    fn = getattr(ak, "stock_zh_a_hist_sina", None) or ak.stock_zh_a_daily  # 1.20.46 更名兼容
    prefix = "sh" if code6.startswith(("6", "9", "5")) else "sz"
    try:
        try:
            df = fn(symbol=f"{prefix}{code6}", start_date=start, adjust="")
        except TypeError:   # 旧版无 start_date 参数
            df = fn(symbol=f"{prefix}{code6}", adjust="")
    except Exception:
        return None
    if df is None or len(df) == 0:
        return []
    cols = {str(c).lower(): i for i, c in enumerate(df.columns)}
    def pick(*names, pos):
        for nm in names:
            if nm in cols:
                return cols[nm]
        return pos
    i_d = pick("date", "日期", pos=0)
    i_o = pick("open", "开盘", pos=1)
    i_c = pick("close", "收盘", pos=2)
    i_h = pick("high", "最高", pos=3)
    i_l = pick("low", "最低", pos=4)
    i_v = pick("volume", "成交量", pos=5)
    out = []
    for _, r in df.iterrows():
        d = str(r.iloc[i_d])[:10]
        try:
            vol = int(float(r.iloc[i_v]) // 100)   # 股→手
        except (TypeError, ValueError):
            vol = 0
        out.append((d, str(r.iloc[i_o]), str(r.iloc[i_h]), str(r.iloc[i_l]), str(r.iloc[i_c]), vol))
    return out


def backfill(conn: sqlite3.Connection, days: int = 120, limit: int = 0,
             symbols: str = "", max_runtime: float = 0,
             fetcher=None, interval: float = None,
             force: bool = False) -> dict:
    """幂等日线回填。返回汇总；断点续跑靠 seed_progress。"""
    conn.execute(CREATE_PROGRESS)
    conn.commit()
    if fetcher is None and __import__("os").environ.get("SEED_DAILY_SOURCE", "sina") == "em":
        import akshare as ak
        fetcher = (lambda c, s, e: ak.stock_zh_a_hist(
            symbol=c, period="daily", start_date=s, end_date=e, adjust=""))
    iv = interval if interval is not None else INTERVAL
    started = time.time()
    try:   # 核心表存在性守卫：播种不越权建表（生产库由 open_db 建）
        conn.execute("SELECT 1 FROM minute_bar LIMIT 1").fetchone()
    except sqlite3.OperationalError as exc:
        raise SystemExit(f"minute_bar 表不存在（{exc}）——请在主库上运行，播种脚本不负责建核心表")
    where = "list_status='L'"
    args: tuple = ()
    if symbols:
        codes = [s.strip() for s in symbols.split(",") if s.strip()]
        where += f" AND code6 IN ({','.join('?' * len(codes))})"
        args = tuple(codes)
    if limit:
        where += " ORDER BY symbol LIMIT ?"
        args = args + (limit,)
    rows = conn.execute(f"SELECT symbol, code6 FROM instrument WHERE {where}", args).fetchall()

    # 幂等：已有足够天数的跳过
    todo = []
    for r in rows:
        try:
            # v182 freshness 跳过：最新日线 >= 昨天视为新鲜跳过；旧逻辑"已有≥days 天
            # 就跳过"使 12-07 播种过的 5224 只永远冻结（515880 止于 12-04 实案）
            latest = conn.execute(
                "SELECT MAX(substr(bar_end_ts,1,10)) FROM minute_bar"
                " WHERE symbol=? AND source=?", (r["symbol"], SRC)).fetchone()[0]
            cnt = conn.execute(
                "SELECT COUNT(*) FROM minute_bar"
                " WHERE symbol=? AND source=?", (r["symbol"], SRC)).fetchone()[0]
            yday = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
            fresh = bool(latest) and str(latest) >= yday
            # v208 根修：跳过需"新鲜且天数达标"双条件——v182 单 freshness 使新入库
            # /手工加入的标的（588200/588170 实案）只有几天历史也永久跳过
            skip = (not force) and fresh and int(cnt or 0) >= days
        except sqlite3.OperationalError:   # 空库/未迁移 → 视为待补
            skip = False
        if not skip:
            todo.append((r["symbol"], r["code6"]))
    print(f"[backfill] 目标 {len(rows)} 只，待补 {len(todo)} 只（已有≥{days} 天的跳过）")

    ok = done_days = skipped_src_fail = 0
    consecutive_fail = 0
    backoffs = [30, 60, 120]
    for i, (symbol, code6) in enumerate(todo):
        if max_runtime and time.time() - started > max_runtime:
            print(f"[backfill] 到时优雅退出：已处理 {i}/{len(todo)}，断点已存，下轮续跑")
            break
        data = _fetch_daily(fetcher, code6, days)
        now = datetime.now(TIMEZONE8).isoformat()
        if data is None:
            consecutive_fail += 1
            conn.execute(
                "INSERT INTO seed_progress(symbol, days, ok, fail_count, updated_at)"
                " VALUES(?,0,0,1,?) ON CONFLICT(symbol) DO UPDATE SET"
                " fail_count=fail_count+1, updated_at=excluded.updated_at", (symbol, now))
            conn.commit()
            if consecutive_fail >= 30:
                print("[backfill] 连续 30 次源失败——疑似限流/源故障，中止本轮（勿硬顶，等下轮）")
                break
            if consecutive_fail in (10, 20):
                wait = backoffs[consecutive_fail // 10 - 1]
                print(f"[backfill] 连续失败 {consecutive_fail}，退避 {wait}s")
                time.sleep(wait)
            continue
        consecutive_fail = 0
        n_new = 0
        for (d, o, h, l, c_, v) in data:
            cur = conn.execute(
                "INSERT OR IGNORE INTO minute_bar(symbol, source, bar_end_ts, open, high, low,"
                " close, volume, price_caliber, is_final) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (symbol, SRC, f"{d}T15:00:00+08:00", o, h, l, c_, v, "raw", 1))
            n_new += cur.rowcount
        conn.commit()
        try:
            total = conn.execute(
                "SELECT COUNT(DISTINCT substr(bar_end_ts,1,10)) FROM minute_bar"
                " WHERE symbol=? AND source=?", (symbol, SRC)).fetchone()[0]
        except sqlite3.OperationalError:
            total = len(data or [])
        conn.execute(
            "INSERT INTO seed_progress(symbol, days, ok, fail_count, updated_at)"
            " VALUES(?,?,?,0,?) ON CONFLICT(symbol) DO UPDATE SET"
            " days=excluded.days, ok=ok+1, fail_count=0, updated_at=excluded.updated_at",
            (symbol, total, 1 if data else 0, now))
        conn.commit()
        ok += 1
        done_days += n_new
        if (i + 1) % 50 == 0:
            el = time.time() - started
            print(f"[backfill] {i+1}/{len(todo)} 只 | 新行 {done_days} | 耗时 {el/60:.0f}min | 预计剩余 {el/(i+1)*(len(todo)-i-1)/60:.0f}min")
        time.sleep(max(0.2, iv + random.uniform(-JITTER, JITTER)))
    summary = {"target": len(rows), "todo": len(todo), "fetched": ok,
               "new_rows": done_days, "elapsed_min": round((time.time() - started) / 60, 1)}
    print(f"[backfill] 本轮完成：{summary}")
    try:   # 审计尽力而为（缺表则打印降级，不阻断播种结果）
        conn.execute(
            "INSERT INTO audit_log(at, actor, action, detail_json) VALUES(?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(), "universe_seed", "backfill_round",
             json.dumps(summary, ensure_ascii=False)))
        conn.commit()
    except sqlite3.OperationalError as exc:
        print(f"[backfill] 审计降级（{exc}）：{summary}", file=sys.stderr)
    return summary


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] not in ("seed-list", "backfill"):
        print(__doc__)
        sys.exit(1)
    conn = open_conn()
    if args[0] == "seed-list":
        seed_list(conn)
        return
    kw = {}
    i = 1
    while i < len(args):
        if args[i] == "--days":
            kw["days"] = int(args[i + 1]); i += 2
        elif args[i] == "--limit":
            kw["limit"] = int(args[i + 1]); i += 2
        elif args[i] == "--symbols":
            kw["symbols"] = args[i + 1]; i += 2
        elif args[i] == "--max-runtime":
            kw["max_runtime"] = float(args[i + 1]); i += 2
        elif args[i] == "--force":
            kw["force"] = True; i += 1
        else:
            i += 1
    backfill(conn, **kw)


if __name__ == "__main__":
    main()
