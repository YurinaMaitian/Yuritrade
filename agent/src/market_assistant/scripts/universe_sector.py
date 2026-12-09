"""板块映射填充（v132）：东财行业板块成员 → instrument.sector。

一次性离线任务（~86 板块逐个拉成员），幂等可重跑；只更新 instrument 已有行，
不建新股。akshare 接口：stock_board_industry_name_em（板块列表）+
stock_board_industry_cons_em（板块成员）。"""
import sqlite3
import time

from .universe_seed import ensure_sector_column


def fill_sectors(conn: sqlite3.Connection, pause: float = 0.3,
                 progress=print) -> dict:
    import akshare as ak
    ensure_sector_column(conn)
    boards = ak.stock_board_industry_name_em()
    name_col = next((c for c in ("板块名称", "name", "board_name") if c in boards.columns), None)
    code_col = next((c for c in ("板块代码", "code", "board_code") if c in boards.columns), None)
    if not name_col:
        return {"error": "板块列表列名未识别", "columns": list(boards.columns)}
    updated = 0
    for _, row in boards.iterrows():
        bname = str(row[name_col])
        bcode = str(row[code_col]) if code_col else ""
        try:
            cons = ak.stock_board_industry_cons_em(symbol=bname)
        except Exception as exc:
            progress(f"[sector] {bname} 拉取失败：{exc}")
            time.sleep(pause)
            continue
        sym_col = next((c for c in ("代码", "code", "股票代码") if c in cons.columns), None)
        if not sym_col:
            continue
        for code6 in cons[sym_col].astype(str):
            code6 = code6.strip().zfill(6)
            cur = conn.execute(
                "UPDATE instrument SET sector=? WHERE code6=? AND (sector IS NULL OR sector='')",
                (bname, code6))
            updated += cur.rowcount
        conn.commit()
        progress(f"[sector] {bname}({bcode}) done")
        time.sleep(pause)
    return {"boards": len(boards), "updated": updated}
