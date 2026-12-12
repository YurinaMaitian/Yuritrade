"""盘中成交量异动（规格 v4 §8.2）：同时段口径，跨时段直接比较禁止。

三条铁律（验收 VOL-001~003）：
- VOL-001：开盘量与午间量不能直接比——所有量比都是"当前同时段 vs 过去 N 个
  有效交易日同一时段"的口径。
- VOL-002：盘中 t 时刻的累计特征只能使用 t 之前的数据；调用方传
  入的必须是截断到 t 的序列，本模块不信任完整日数据。
- VOL-003：集合竞价 / 开盘后首 5 分钟 / 连续竞价 / 午间前后 / 收盘阶段
  分桶计算，桶间不混。

robust_z：MAD=0 或样本不足时返回 (None, 原因)，绝不输出无穷大或伪造异常值。
成交量异常只表示交易活动异常，不自动产生多空方向（§8.2）。
换手率只有可靠且当时可知的流通股本存在时才计算，否则为空。
"""

from __future__ import annotations

import statistics
from decimal import Decimal
from typing import Optional, Sequence

DEFAULT_N = 20          # 默认历史窗口（有效交易日），一次实验内不得中途修改
MIN_ROBUST_Z_SAMPLES = 10   # robust_z 最少样本


class VolumeAnomalyError(ValueError):
    """量比输入非法（负量等）。"""


# ---------------------------------------------------------------------------
# 分桶
# ---------------------------------------------------------------------------

def intraday_bucket(ts: str) -> str:
    """按 bar_end_ts（HH:MM）分桶（§8.2 分桶要求）。"""
    hhmm = ts[11:16] if len(ts) >= 16 else ts[:5]
    if hhmm <= "09:25":
        return "auction"            # 开盘集合竞价
    if hhmm <= "09:35":
        return "open_5m"            # 开盘后首 5 分钟
    if hhmm <= "11:30":
        return "am_continuous"      # 上午连续竞价
    if hhmm <= "13:00":
        return "midday"             # 午间前后
    if hhmm <= "14:30":
        return "pm_continuous"      # 下午连续竞价
    return "close_30m"              # 收盘阶段（含尾盘半小时）


BUCKETS = ("auction", "open_5m", "am_continuous", "midday",
           "pm_continuous", "close_30m")


# ---------------------------------------------------------------------------
# 量比三件套
# ---------------------------------------------------------------------------

def _check_nonneg_int(name: str, v: int) -> None:
    if int(v) < 0:
        raise VolumeAnomalyError(f"{name} 为负: {v}（负量必须显式处理，不得进入量比）")


def median_or_none(vals: Sequence[int]) -> Optional[Decimal]:
    if not vals:
        return None
    return Decimal(str(statistics.median(int(v) for v in vals)))


def rvol_bar(bucket_volume_today: int, same_bucket_history: Sequence[int],
             n: int = DEFAULT_N) -> Optional[Decimal]:
    """当前同时段成交量 / 过去 N 个有效交易日同一时段成交量中位数。

    历史样本不足 N 个 -> None（显示样本不足，不猜）。
    same_bucket_history 必须是同一 intraday_bucket 的历史量（调用方保证，
    build_bucket_history 可代劳）。
    """
    _check_nonneg_int("bucket_volume_today", bucket_volume_today)
    hist = [int(v) for v in same_bucket_history]
    if len(hist) < n:
        return None                     # VOL-001：样本不足返回空
    base = median_or_none(hist)
    if base is None or base <= 0:
        return None
    return Decimal(int(bucket_volume_today)) / base


def rvol_cum(cum_today_to_t: int, history_cum_same_time: Sequence[int],
             n: int = DEFAULT_N) -> Optional[Decimal]:
    """今日截至 t 累计量 / 过去 N 日截至同一时刻累计量中位数。

    VOL-002：cum_today_to_t 只能是 t 之前的累计；本函数无法验证这一点，
    调用方必须用截断序列（cum_volume_to 可代劳），用完整日数据是调用方违规。
    """
    _check_nonneg_int("cum_today_to_t", cum_today_to_t)
    hist = [int(v) for v in history_cum_same_time]
    if len(hist) < n:
        return None
    base = median_or_none(hist)
    if base is None or base <= 0:
        return None
    return Decimal(int(cum_today_to_t)) / base


def cum_volume_to(bars: Sequence[tuple[str, int]], t: str) -> int:
    """截断累计：只统计 bar_end_ts <= t 的量（含 t，t 为已完成 bar）。

    bars: [(bar_end_ts, volume), ...]，乱序先按时间排序后截断。
    """
    ordered = sorted((b for b in bars if b[0] <= t), key=lambda b: b[0])
    for _, v in ordered:
        _check_nonneg_int("volume", v)
    return sum(int(v) for _, v in ordered)


def robust_z(log_values: Sequence[float]) -> tuple[Optional[Decimal], Optional[str]]:
    """[log1p(v) - median] / [1.4826 x MAD]。

    MAD=0 -> (None, "MAD=0，无法计算稳健 z（可能全部等量）")；
    样本不足 -> (None, "样本不足")。绝不返回无穷大。
    """
    vals = [float(v) for v in log_values]
    if len(vals) < MIN_ROBUST_Z_SAMPLES:
        return None, f"样本不足: {len(vals)} < {MIN_ROBUST_Z_SAMPLES}"
    med = statistics.median(vals)
    mad = statistics.median(abs(v - med) for v in vals)
    if mad == 0:
        return None, "MAD=0，无法计算稳健 z（序列可能全部等量）"
    z = (vals[-1] - med) / (1.4826 * mad)
    return Decimal(str(round(z, 4))), None


def build_bucket_history(day_bars: dict[str, Sequence[tuple[str, int]]],
                         bucket: str) -> list[int]:
    """从 {day: [(bar_end_ts, volume), ...]} 提取指定桶的每日量序列（VOL-003）。

    只取该桶的 bar 求和（auction/open_5m 等桶内可能多根 bar），
    天然保证"同时段"口径；days 不足 N 由 rvol_bar 返回空。
    """
    out: list[int] = []
    for day in sorted(day_bars):
        total = sum(int(v) for ts, v in day_bars[day]
                    if intraday_bucket(ts) == bucket)
        _check_nonneg_int(f"{day}/{bucket}", total)
        out.append(total)
    return out


# ---------------------------------------------------------------------------
# 换手率（可选，无可靠流通股本 -> 空）
# ---------------------------------------------------------------------------

def turnover_rate(volume_shares: int,
                  float_shares: Optional[int]) -> Optional[Decimal]:
    """换手率 = 成交量 / 流通股本。流通股本未知或 <=0 -> None（§8.2）。"""
    _check_nonneg_int("volume_shares", volume_shares)
    if not float_shares or int(float_shares) <= 0:
        return None
    return Decimal(int(volume_shares)) / Decimal(int(float_shares))
