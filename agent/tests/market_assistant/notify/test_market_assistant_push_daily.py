"""推送开关（MA_PUSH_MODE）+ 日线按需补取缓存。"""

from __future__ import annotations

from pathlib import Path

import src.market_assistant.db as ma_db
from src.market_assistant.notifications import outbox as ob_mod
from src.market_assistant.scripts.prepare_daily_history import ensure_daily_history


def _conn(tmp_path: Path):
    return ma_db.open_db(tmp_path / "t.db")


class _FakeDF:
    columns = ["日期", "开盘", "最高", "最低", "收盘", "成交量"]
    def __init__(self, rows):
        self._rows = rows
    def iterrows(self):
        for r in self._rows:
            yield None, {"日期": r[0], "开盘": r[1], "最高": r[2],
                         "最低": r[3], "收盘": r[4], "成交量": r[5]}


def _fake_loader(sym, start, end):
    """返回 [end-1, end] 两根日线（覆盖窗口内，缓存判定才能命中）。"""
    from datetime import date
    e = date.fromisoformat(end)
    rows = [(e.replace(day=e.day - i).isoformat() if e.day > i else end,
             10 + i * 0.5, 11 + i * 0.5, 10, 11, 1000 + i * 1000)
            for i in (1, 0)]
    return _FakeDF(rows)


def test_enqueue_always_inserts_v67(tmp_path):
    """v67 解耦：入库不再看推送总闸——notification 是面板/工作台数据源，可见性
    必须与投递策略解耦；p2/p3 的投递取舍归派发侧决定。所有优先级都入库。"""
    old = ob_mod._PUSH_MODE
    try:
        ob_mod._PUSH_MODE = "filtered"   # 即便 filtered 模式也不拦入库
        c = _conn(tmp_path)
        assert ob_mod.enqueue(c, "qq", "t", "b", "k-p2", "p2") is not None
        assert ob_mod.enqueue(c, "qq", "t", "b", "k-p3", "p3") is not None
        assert ob_mod.enqueue(c, "qq", "t", "b", "k-p1", "p1") is not None
        assert ob_mod.enqueue(c, "qq", "t", "b", "k-p0", "p0") is not None
        n = c.execute("SELECT COUNT(*) FROM notification").fetchone()[0]
        assert n == 4
    finally:
        ob_mod._PUSH_MODE = old


def test_all_mode_passes_everything(tmp_path):
    """all（开发观察模式）：所有优先级放行。"""
    old = ob_mod._PUSH_MODE
    try:
        ob_mod._PUSH_MODE = "all"
        c = _conn(tmp_path)
        assert ob_mod.enqueue(c, "qq", "t", "b", "k1", "p3") is not None
        assert ob_mod.enqueue(c, "qq", "t", "b", "k2", "p2") is not None
    finally:
        ob_mod._PUSH_MODE = old


def test_ensure_daily_history_caches(tmp_path):
    """补取幂等：首次写入，二次纯缓存命中零请求（loader 计数验证）。"""
    c = _conn(tmp_path)
    calls = {"n": 0}
    def counting_loader(sym, s, e):
        calls["n"] += 1
        return _fake_loader(sym, s, e)
    n1 = ensure_daily_history(c, "600176", 2, loader=counting_loader, sleep_s=0)
    assert n1 == 2 and calls["n"] == 1
    n2 = ensure_daily_history(c, "600176", 2, loader=counting_loader, sleep_s=0)
    assert n2 == 0 and calls["n"] == 1     # 覆盖窗口内已有 2 根 ≥ 2*0.8，纯缓存命中
    rows = c.execute("SELECT symbol, source, bar_end_ts, close FROM minute_bar"
                     " WHERE source='akshare_daily' ORDER BY bar_end_ts").fetchall()
    assert len(rows) == 2
    assert rows[0]["symbol"] == "600176.SH"
    assert rows[0]["bar_end_ts"].endswith("T15:00:00+08:00")
