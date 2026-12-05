"""R1 数据适配器验收：cninfo 解析+可见时间规则 / akshare 日线转换（全部 fixture，无网络）。"""
from decimal import Decimal
import json
import pytest

from src.market_assistant import db as ma_db
from src.market_assistant.adapters import cninfo as cn
from src.market_assistant.adapters import quotes as q
from src.market_assistant.timegate import TimeGate

# ---- cninfo 响应 fixture（与真实接口同构） ----
FIXTURE_JSON = json.dumps({
    "totalAnnouncement": 3,
    "announcements": [
        {"announcementId": "1", "announcementTitle": "关于子公司停产的公告",
         "announcementTime": 1780534800000,   # 2026-06-04T09:00:00+08:00（周四盘中）
         "adjunctUrl": "finalpage/2026-06-04/1.PDF"},
        {"announcementId": "2", "announcementTitle": "晚间补充公告",
         "announcementTime": 1780567200000,   # 2026-06-04T18:00:00+08:00（盘后）
         "adjunctUrl": "finalpage/2026-06-04/2.PDF"},
        {"announcementId": "3", "announcementTitle": "周五晚间公告",
         "announcementTime": 1780653600000,   # 2026-06-05T18:00:00+08:00（周五盘后）
         "adjunctUrl": "finalpage/2026-06-05/3.PDF"},
    ],
}).encode()


ORG_FIXTURE = json.dumps({
    "stockList": [{"code": "600176", "orgId": "gssh0600176"},
                  {"code": "000823", "orgId": "9900002458"}],
}).encode()


def fixture_fetcher(pages: list[bytes]):
    calls = {"n": 0, "forms": []}
    def fetch(url, form):
        if url.endswith("szse_stock.json"):
            return ORG_FIXTURE
        calls["forms"].append(form or {})
        i = min(calls["n"], len(pages) - 1)
        calls["n"] += 1
        return pages[i]
    return fetch, calls


@pytest.fixture
def calendar(tmp_path):
    conn = ma_db.open_db(tmp_path / "assistant.db")
    for d, o in [("2026-06-03",1),("2026-06-04",1),("2026-06-05",1),
                 ("2026-06-06",0),("2026-06-07",0),("2026-06-08",1)]:
        ma_db.insert_calendar_day(conn, d, "cn_a", bool(o), "fixture")
    yield conn, TimeGate(conn)
    conn.close()


def test_cninfo_parse_and_paginate(calendar):
    fetch, calls = fixture_fetcher([FIXTURE_JSON, json.dumps({"announcements": []}).encode()])
    anns = cn.fetch_announcements("600176", "2026-06-01", "2026-06-30", fetcher=fetch, page_size=3)
    assert [a.title for a in anns] == ["关于子公司停产的公告", "晚间补充公告", "周五晚间公告"]
    # stock 参数必须 "代码,orgId"，否则 cninfo 返回空
    assert calls["forms"][0]["stock"] == "600176,gssh0600176"
    assert anns[0].full_url.startswith("http://static.cninfo.com.cn/finalpage/")
    assert anns[0].published_at == "2026-06-04T09:00:00+08:00"


def test_visible_time_rules(calendar):
    conn, gate = calendar
    iso = cn.visible_time
    assert iso("2026-06-04T09:00:00+08:00", gate.is_session_open, gate.next_session) == "2026-06-04T09:00:00+08:00"   # 盘中当日可见
    assert iso("2026-06-04T18:00:00+08:00", gate.is_session_open, gate.next_session) == "2026-06-05T09:00:00+08:00"   # 盘后次日
    assert iso("2026-06-05T18:00:00+08:00", gate.is_session_open, gate.next_session) == "2026-06-08T09:00:00+08:00"   # 周五→周一
    assert iso("2026-06-06T10:00:00+08:00", gate.is_session_open, gate.next_session) == "2026-06-08T09:00:00+08:00"   # 周末→周一


def test_visible_time_fail_closed(calendar):
    conn, gate = calendar
    conn.execute("DELETE FROM trading_calendar WHERE trade_date > '2026-06-05'")
    conn.commit()
    with pytest.raises(RuntimeError):
        cn.visible_time("2026-06-05T18:00:00+08:00", gate.is_session_open, gate.next_session)


def test_to_raw_document(calendar):
    ann = cn.CninfoAnnouncement("9", "600176.SH", "测试公告", "2026-06-04T09:00:00+08:00",
                                "finalpage/2026-06-04/9.PDF", "sse")
    doc = cn.to_raw_document(ann, b"%PDF-1.4 fake")
    assert doc.content_type == "application/pdf"
    assert doc.published_at == "2026-06-04"          # 去重键日期粒度


# ---- akshare 日线 fixture（与 stock_zh_a_hist 输出同构） ----
def make_df(rows):
    import pandas as pd
    return pd.DataFrame(rows, columns=["日期","开盘","收盘","最高","最低","成交量"])


def test_df_to_bars_unadjusted():
    df = make_df([["2026-06-04", 10.5, 10.8, 10.9, 10.4, 1234567]])
    bars = q.df_to_bars(df, "600176.SH")
    assert len(bars) == 1
    b = bars[0]
    assert b.source_ts == "2026-06-04T15:00:00+08:00"
    assert b.open == Decimal("10.5") and b.close == Decimal("10.8")
    assert b.volume == 1234567


def test_fetch_daily_bars_forces_unadjusted():
    calls = {}
    def fake_loader(**kw):
        calls.update(kw)
        return make_df([["2026-06-04", 10.5, 10.8, 10.9, 10.4, 100]])
    q.fetch_daily_bars("600176", "2026-06-01", "2026-06-30", loader=fake_loader)
    assert calls["adjust"] == ""                     # 硬约束：未复权

def test_bars_chronological():
    df = make_df([["2026-06-05", 10.8, 10.9, 11.0, 10.7, 200],
                  ["2026-06-04", 10.5, 10.8, 10.9, 10.4, 100]])
    bars = q.df_to_bars(df, "600176.SH")
    assert [b.source_ts[:10] for b in bars] == ["2026-06-05", "2026-06-04"]
