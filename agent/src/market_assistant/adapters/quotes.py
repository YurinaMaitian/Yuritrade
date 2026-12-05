"""akshare 未复权日线适配器（R1 回放的行情源）。

纪律：只允许未复权价格（adjust=""）进入成交路径；复权价仅研究用。
loader 可注入：测试喂 DataFrame，真实路径用 akshare。
"""

from __future__ import annotations

from typing import Callable, Optional

from ..broker.engine import Bar

Loader = Callable[..., "object"]   # akshare stock_zh_a_hist 兼容签名


def check_source_approved(conn, source_id: str, strict: bool = False) -> bool:
    """MD-001 门禁：未验证源不得进入前向/冻结史料。

    strict=True 时未批准直接抛错（fail-closed）；默认 warn 并返回 False，
    由调用方决定降级。回放研究默认 strict=False 并打印警告。
    """
    from ..mdval import is_approved
    ok = is_approved(conn, source_id)
    if not ok:
        msg = (f"分钟源 {source_id} 未通过 data_source_validation（MD-001）；"
               f"{'fail-closed' if strict else '降级为 historical_backfill 口径'}")
        if strict:
            raise RuntimeError(msg)
        import warnings
        warnings.warn(msg)
    return ok


def real_loader_chain() -> Loader:
    """三级回退：东财 → 新浪 → 腾讯。任何一个抛错就降级下一个。

    东财 push2 对陌生 IP 极易限流（且 akshare 把任何连接错误都报成限流），
    新浪/腾讯接口宽松得多。未复权硬约束对三源一致（adjust=""）。
    """
    import akshare as ak

    def chain(symbol: str, start_date: str, end_date: str, adjust: str = "",
              period: str = "daily"):
        assert adjust == "", "成交路径只允许未复权价格"
        assert period == "daily", "R1 回放仅使用日线"
        s, e = start_date.replace("-", ""), end_date.replace("-", "")
        prefix = "sh" if symbol.startswith(("6", "5")) else "sz"
        errors: list[str] = []
        em = getattr(ak, "stock_zh_a_hist_em", None) or getattr(ak, "stock_zh_a_hist", None)
        df = None
        if em is not None:
            try:
                df = em(symbol=symbol, period="daily", start_date=s, end_date=e, adjust="")
            except Exception as exc:
                errors.append(f"eastmoney:{type(exc).__name__}")
        # ETF（5 开头）个股接口常返回空：走东财基金 ETF 日线
        if (df is None or len(df) == 0) and symbol.startswith("5"):
            try:
                df = ak.fund_etf_hist_em(symbol=symbol, period="daily",
                                         start_date=s, end_date=e, adjust="")
            except Exception as exc:
                errors.append(f"etf_em:{type(exc).__name__}")
        if df is not None and len(df) > 0:
            return df
        try:
            return ak.stock_zh_a_daily(symbol=prefix + symbol, start_date=s, end_date=e, adjust="")
        except Exception as exc:
            errors.append(f"sina:{type(exc).__name__}")
        try:
            return ak.stock_zh_a_hist_tx(symbol=prefix + symbol, start_date=s, end_date=e, adjust="")
        except Exception as exc:
            errors.append(f"tencent:{type(exc).__name__}")
        raise RuntimeError("全部行情源失败（" + "; ".join(errors) + "）：请检查网络或稍后重试")
    return chain


def real_loader() -> Loader:
    return real_loader_chain()


def fetch_daily_bars(symbol6: str, start_date: str, end_date: str,
                     loader: Optional[Loader] = None):
    """拉取未复权日线。symbol6 为六位代码（如 600176）。"""
    loader = loader or real_loader()
    df = loader(symbol=symbol6, period="daily",
                start_date=start_date.replace("-", ""),
                end_date=end_date.replace("-", ""),
                adjust="")                       # 硬约束：未复权
    return df


_COL_ALIASES = {
    "date": ["日期", "date", "trade_date"],
    "open": ["开盘", "open"],
    "high": ["最高", "high"],
    "low": ["最低", "low"],
    "close": ["收盘", "close"],
    "volume": ["成交量", "volume"],
}


def _pick(columns, key: str) -> str:
    for c in _COL_ALIASES[key]:
        if c in columns:
            return c
    raise KeyError(f"找不到列 {key}，实际列：{list(columns)}")


def df_to_bars(df, symbol: str) -> list[Bar]:
    """DataFrame → Bar 列表（列名容错映射）。日线 bar 完成时间记为当日 15:00。"""
    from decimal import Decimal
    cols = {k: _pick(df.columns, k) for k in _COL_ALIASES}
    bars: list[Bar] = []
    for _, row in df.iterrows():
        date = str(row[cols["date"]])[:10]
        bars.append(Bar(
            symbol=symbol,
            source_ts=f"{date}T15:00:00+08:00",
            open=Decimal(str(row[cols["open"]])),
            high=Decimal(str(row[cols["high"]])),
            low=Decimal(str(row[cols["low"]])),
            close=Decimal(str(row[cols["close"]])),
            volume=int(row[cols["volume"]]),
        ))
    return bars
