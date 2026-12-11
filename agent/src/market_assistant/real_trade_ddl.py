"""real_trade 建表 DDL 唯一权威（v159 设立，v160 补分号）。

血泪史：db.py _SCHEMA_P4 曾带严格版（fee 等 8 列 NOT NULL），与 real_account
宽松版并存——谁先建表谁生效：Windows 本机测试库走了严格版，pending 语义写
fee=None 撞 NOT NULL（v136 实案）；v158 删 db.py DDL 导致 real_portfolio 等
未 ensure 的路径 no such table（p4 六连挂）；v159 拼接缺分号致 executescript 整串
语法错误、open_db 全量迁移爆炸（数百测试实案）。

规矩：real_trade 的 DDL 只许改本文件；db.py / real_account.py 一律从这里取。
"""
REAL_TRADE_DDL = """CREATE TABLE IF NOT EXISTS real_trade(
 trade_id TEXT PRIMARY KEY, account_id TEXT, symbol TEXT, side TEXT,
 quantity INTEGER, price TEXT, amount TEXT, fee TEXT, traded_date TEXT,
 confirmed_at TEXT, confirmed_by TEXT, source TEXT, created_at TEXT,
 superseded_by TEXT);"""
