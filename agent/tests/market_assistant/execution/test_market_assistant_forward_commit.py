"""v58 回归：real_bar_source 在全部重复 bar 时也必须关闭写事务。

事故链（2026-12-07）：INSERT OR IGNORE 全重复 → n_new==0 → 跳过 commit →
写事务无限期悬挂 → WAL 检查点被钉死 → 全局 database is locked。
"""
import sqlite3
from decimal import Decimal

import pandas as pd

from src.market_assistant.forward import real_bar_source


def _mkconn(tmp_path):
    conn = sqlite3.connect(tmp_path / "mb.db")
    conn.execute("""CREATE TABLE minute_bar(symbol TEXT, source TEXT, bar_end_ts TEXT,
        open TEXT, high TEXT, low TEXT, close TEXT, volume INTEGER,
        price_caliber TEXT, is_final INTEGER, PRIMARY KEY(symbol, source, bar_end_ts))""")
    return conn


def _df(ts="2026-12-07T10:00:00"):
    return pd.DataFrame([{
        "时间": ts, "开盘": "10.00", "最高": "10.10", "最低": "9.90",
        "收盘": "10.05", "成交量": 1000}])


def test_source_commits_even_when_all_bars_duplicate(tmp_path):
    conn = _mkconn(tmp_path)
    src = real_bar_source(["600176"], minute_fetcher=lambda s6: _df(), db_conn=conn)
    out1 = src()                       # 首次：新 bar，commit（n_new=1）
    assert out1 and not conn.in_transaction
    out2 = src()                       # 稳态：全重复，n_new=0 也必须在返回前提交
    assert out2                          # 最新 bar 仍会返回
    assert not conn.in_transaction, "写事务悬挂——WAL 检查点将被钉死"
    conn.close()
    # 旁证：悬挂事务钉死检查点的机制在 WAL 下表现为另一连接写入立即获锁
