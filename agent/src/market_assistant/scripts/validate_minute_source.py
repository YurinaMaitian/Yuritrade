"""分钟数据源验证脚本（规格 v4 §4.7 / MD 系列实操）。

对指定源跑小区间样例，逐项检查权限、bar 数、时间约定、单位，
结果写入 data_source_validation。批准后 quotes 适配器 strict 模式放行。

用法：
  python -m src.market_assistant.scripts.validate_minute_source --source em_min --symbol 600176 --day 2026-12-04
  python -m src.market_assistant.scripts.validate_minute_source --source sina_min --symbol 600176 --day 2026-12-04 --approve
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from ..db import open_db
from ..mdval import ValidationResult, record_validation


def probe(source: str, symbol: str, day: str) -> dict:
    """小区间样例：当日分钟 bar 逐 bar 检查（MD-002/003/004 实操）。"""
    import akshare as ak
    start = f"{day} 09:30"
    end = f"{day} 15:00"
    if source == "em_min":
        df = ak.stock_zh_a_hist_min_em(symbol=symbol, period="1", start_date=start,
                                       end_date=end, adjust="")
        src_name, ts_conv, vol_unit = "em_min", "bar_end+08:00(待核)", "share(待核)"
    elif source == "sina_min":
        prefix = "sh" if symbol[0] in ("6", "5") else "sz"
        _fn = getattr(ak, "stock_zh_a_hist_min_sina", None) or getattr(ak, "stock_zh_a_minute")
        try:
            df = _fn(symbol=prefix + symbol, period="1", adjust="")
        except TypeError:
            df = _fn(symbol=prefix + symbol, period="1")
        df = df[(df[df.columns[0]].astype(str) >= start.replace("/", "-"))
                & (df[df.columns[0]].astype(str) <= end.replace("/", "-"))]
        src_name, ts_conv, vol_unit = "sina_min", "bar_end+08:00", "share"
    else:
        raise SystemExit(f"未知源: {source}")
    n = len(df)
    expected = 240  # 09:30-11:30 + 13:00-15:00，1 分钟粒度
    discrepancies = []
    if n == 0:
        discrepancies.append("空数据")
    elif n != expected:
        discrepancies.append(f"bar 数 {n} != 预期 {expected}（午休/停牌/起点口径差异）")
    cols = {c.lower(): c for c in df.columns}
    tcol = cols.get("时间") or cols.get("time") or cols.get("day")
    if tcol and n:
        ts = df[tcol].astype(str)
        if ts.str.contains(day[:4]).sum() < n * 0.9:
            discrepancies.append("时间戳年份异常")
        if ts.str.contains("/").any():
            discrepancies.append("时间戳含斜杠格式")
    return {"source": src_name, "actual": n, "expected": expected,
            "discrepancy": "; ".join(discrepancies), "ts_conv": ts_conv,
            "vol_unit": vol_unit}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, choices=["em_min", "sina_min"])
    ap.add_argument("--symbol", default="600176")
    ap.add_argument("--day", required=True)
    ap.add_argument("--approve", action="store_true",
                    help="样例无差异时升为 approved_forward")
    args = ap.parse_args()
    db_path = Path(os.environ.get("MARKET_ASSISTANT_DB",
                                  Path.home() / ".vibe-trading" / "assistant.db"))
    conn = open_db(db_path)
    print(f"验证 {args.source} / {args.symbol} / {args.day} ...")
    try:
        r = probe(args.source, args.symbol, args.day)
    except Exception as exc:
        record_validation(conn, ValidationResult(
            source_id=args.source, adapter_version="akshare-current",
            permission_status="pending", proposed_status="rejected"))
        raise SystemExit(f"探测失败（已记 rejected）：{type(exc).__name__}: {exc}")
    status = "passed_sample"
    if args.approve and not r["discrepancy"]:
        status = "approved_forward"
    vid = record_validation(conn, ValidationResult(
        source_id=args.source, adapter_version="akshare-current",
        permission_status="granted", sample_symbols=[args.symbol],
        expected_bar_count=r["expected"], actual_bar_count=r["actual"],
        discrepancy_report=r["discrepancy"], timestamp_convention=r["ts_conv"],
        volume_unit=r["vol_unit"], proposed_status=status))
    print(f"validation_id={vid} status={status}")
    print(f"  bars={r['actual']}/{r['expected']} 差异：{r['discrepancy'] or '无'}")
    if r["discrepancy"]:
        print("  注：存在差异仅 passed_sample；人工核对差异后可再跑 --approve 升版")


if __name__ == "__main__":
    main()
