// v181：SymbolChart — lightweight-charts(TradingView 开源, Apache-2.0) 重写
// 解决 v41 自绘 SVG 的七连击：时间轴/缩放滑动/悬停十字光标(原生)、
// 分时↔分钟K↔日K 三模式、MA5/MA20 叠加、paper/real 双色 B/S 标记(createSeriesMarkers)。
// 数据契约（v180 后端）：{ symbol, bars: 分钟线[], daily: 日线[], marks: [{ts, side, price, quantity, source}] }
import { useEffect, useRef, useState } from "react";
import {
  createChart, CandlestickSeries, AreaSeries, LineSeries, HistogramSeries,
  ColorType, createSeriesMarkers,
  type IChartApi, type ISeriesApi, type UTCTimestamp, type SeriesMarker,
} from "lightweight-charts";

type Bar = { bar_end_ts?: string; open?: string | number; high?: string | number; low?: string | number; close?: string | number; volume?: string | number; t?: string };
type Mark = { ts?: string; side?: string; price?: string | number; quantity?: number; source?: string };
type Data = { bars?: Bar[]; daily?: Bar[]; marks?: Mark[] };

// "2026-12-10T09:31" / "2026-12-10" → 本地时区 UNIX 秒（用户 CST，与 bar 时间一致）
function toTime(s?: string): UTCTimestamp | null {
  if (!s) return null;
  // v188：感知时区后缀——"+00:00"/"Z" 结尾按 UTC 解析（Date.parse 处理偏移），裸串本地构造
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/.exec(s);
  if (!m) return null;
  const rest = s.slice(m[0].length);
  if (/([+-]\d{2}:?\d{2}|Z)$/.test(rest) || rest.includes("+00:00")) {
    const p = Date.parse(s.includes("T") ? s : s.replace(" ", "T"));
    if (!Number.isNaN(p)) return Math.floor(p / 1000) as UTCTimestamp;
  }
  const d = m[4]
    ? new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5])
    : new Date(+m[1], +m[2] - 1, +m[3]);
  return Math.floor(d.getTime() / 1000) as UTCTimestamp;
}
const n = (v: any) => Number(v ?? 0) || 0;
const barTime = (b: Bar) => toTime(b.bar_end_ts || (b as any).t);

function ma(closes: { time: UTCTimestamp; value: number }[], win: number) {
  const out: { time: UTCTimestamp; value: number }[] = [];
  for (let i = win - 1; i < closes.length; i++) {
    let s = 0;
    for (let j = i - win + 1; j <= i; j++) s += closes[j].value;
    out.push({ time: closes[i].time, value: s / win });
  }
  return out;
}

const UP = "#b0452e", DOWN = "#2e7d4f", GRID = "#eee3cf", TXT = "#8a7a63", MA5 = "#d4a017", MA20 = "#5b7fb4";

export default function SymbolChart({ data }: { data: Data }) {
  const elRef = useRef<HTMLDivElement>(null);
  const [mode, setMode] = useState<"area" | "min" | "day">("area");

  useEffect(() => {
    const el = elRef.current;
    if (!el) return;
    const srcBars = (mode === "day" ? data.daily : data.bars) || [];
    const candles = srcBars
      .map((b) => ({ time: barTime(b), o: n(b.open), h: n(b.high), l: n(b.low), c: n(b.close), v: n(b.volume), amt: n((b as any).amount) }))
      .filter((b) => b.time !== null)
      .sort((a, b) => (a.time as number) - (b.time as number));
    el.innerHTML = "";
    if (candles.length === 0) {
      el.innerHTML = '<div style="text-align:center;color:#a2937c;padding:32px 0;font-size:12px">该标的暂无 K 线数据（池外标的仅日线，加入持仓/候选后自动补分钟线）</div>';
      return;
    }
    const chart: IChartApi = createChart(el, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: TXT, fontSize: 10 },
      localization: { locale: "zh-CN", timeZone: "Asia/Shanghai" },  // v187：库默认 UTC 渲染，北京时间对齐
      grid: { vertLines: { color: GRID }, horzLines: { color: GRID } },
      crosshair: { mode: 0, vertLine: { labelBackgroundColor: "#3d2f1f" }, horzLine: { labelBackgroundColor: "#3d2f1f" } },
      rightPriceScale: { borderColor: "#e8dcc8" },
      timeScale: { borderColor: "#e8dcc8", timeVisible: mode !== "day", secondsVisible: false },
    });
    let series: ISeriesApi<"Candlestick"> | ISeriesApi<"Area">;
    if (mode === "area") {
      series = chart.addSeries(AreaSeries, {
        lineColor: UP, lineWidth: 2, priceLineVisible: false, crosshairMarkerRadius: 3,
        topColor: "rgba(176,69,46,0.22)", bottomColor: "rgba(176,69,46,0.02)",
      });
      series.setData(candles.map((b) => ({ time: b.time as UTCTimestamp, value: b.c })));
    } else {
      series = chart.addSeries(CandlestickSeries, {
        upColor: UP, downColor: DOWN, borderUpColor: UP, borderDownColor: DOWN,
        wickUpColor: UP, wickDownColor: DOWN,
      });
      series.setData(candles.map((b) => ({ time: b.time as UTCTimestamp, open: b.o, high: b.h, low: b.l, close: b.c })));
      // MA5/MA20 叠加（K 线模式）
      const closes = candles.map((b) => ({ time: b.time as UTCTimestamp, value: b.c }));
      const l5 = chart.addSeries(LineSeries, { color: MA5, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      l5.setData(ma(closes, 5));
      const l20 = chart.addSeries(LineSeries, { color: MA20, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      l20.setData(ma(closes, 20));
    }
    // B/S 标记：真实成交 arrowUp/Down（实心箭头），模拟 circle；红买绿卖
    const times = new Set(candles.map((b) => b.time as number));
    const nearest = (t: number): UTCTimestamp | null => {
      if (times.has(t)) return t as UTCTimestamp;
      let best: number | null = null, bd = Infinity;
      times.forEach((x) => { const d = Math.abs(x - t); if (d < bd) { bd = d; best = x; } });
      // 真实成交标注允许落在最近一根 bar（日内时间对齐到分钟级）
      return (bd <= 24 * 3600 && best !== null ? best : null) as UTCTimestamp | null;
    };
    const markers: SeriesMarker<UTCTimestamp>[] = [];
    (data.marks || []).forEach((m) => {
      const t = toTime(m.ts);
      if (t === null) return;
      const nt = nearest(t as number);
      if (nt === null) return;
      const buy = m.side === "buy";
      const real = m.source === "real";
      markers.push({
        time: nt, position: buy ? "belowBar" : "aboveBar",
        color: buy ? UP : DOWN, shape: real ? (buy ? "arrowUp" : "arrowDown") : "circle",
        text: `${buy ? "B" : "S"}${real ? "" : "·模"}`,
      });
    });
    markers.sort((a, b) => (a.time as number) - (b.time as number));
    if (markers.length) createSeriesMarkers(series, markers);
    // v186 成交量副图（pane 1）+ 悬停信息卡 + 分时当日均价线
    const volSeries = chart.addSeries(HistogramSeries, {
      priceFormat: { type: "volume" }, priceScaleId: "vol",
    }, 1);
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    volSeries.setData(candles.map((b) => ({ time: b.time as UTCTimestamp, value: b.v, color: b.c >= b.o ? "rgba(176,69,46,0.55)" : "rgba(46,125,79,0.55)" })));
    if (mode === "area") {
      // 当日均价线：累计成交额/累计成交量（分时图惯例）
      let ca = 0, cv = 0;
      const avg = candles.map((b) => { ca += b.amt; cv += b.v; return { time: b.time as UTCTimestamp, value: cv > 0 ? ca / cv : b.c }; });
      const avgLine = chart.addSeries(LineSeries, { color: "#8a7a63", lineStyle: 2, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      avgLine.setData(avg);
    }
    const tip = document.createElement("div");
    tip.style.cssText = "position:absolute;z-index:20;pointer-events:none;background:#3d2f1f;color:#f5ecd9;font-size:11px;padding:6px 8px;border-radius:6px;display:none;line-height:1.6;white-space:nowrap";
    el.style.position = "relative";
    el.appendChild(tip);
    chart.subscribeCrosshairMove((param) => {
      const cd = param.seriesData.get(series) as any;
      if (!param.point || !cd || !cd.time) { tip.style.display = "none"; return; }
      const vd = param.seriesData.get(volSeries) as any;
      const idx = candles.findIndex((b) => b.time === cd.time);
      let html: string;
      if (cd.value !== undefined) {
        // v188 分时（area）形态：仅价+涨跌幅+量（修复 151 条 toFixed 崩溃——area 点无 OHLC）
        const prev = idx > 0 ? candles[idx - 1].c : Number(cd.value);
        const pct = prev ? (((Number(cd.value) - prev) / prev) * 100).toFixed(2) : "—";
        html = `价 <b>${Number(cd.value).toFixed(3)}（${pct}%）</b><br>量 ${(vd?.value ?? 0).toLocaleString()}`;
      } else {
        const prev = idx > 0 ? candles[idx - 1].c : Number(cd.open ?? 0);
        const pct = prev ? (((Number(cd.close) - prev) / prev) * 100).toFixed(2) : "—";
        const col = Number(cd.close) >= Number(cd.open) ? "#e8a48c" : "#a3d4b0";
        html = `开 ${Number(cd.open).toFixed(3)} 高 ${Number(cd.high).toFixed(3)} 低 ${Number(cd.low).toFixed(3)} 收 <b style="color:${col}">${Number(cd.close).toFixed(3)}（${pct}%）</b><br>量 ${(vd?.value ?? 0).toLocaleString()}`;
      }
      tip.innerHTML = html;
      tip.style.display = "block";
      const x = Math.min(param.point.x + 14, el.clientWidth - 190);
      tip.style.left = x + "px";
      tip.style.top = Math.max(param.point.y - 46, 4) + "px";
    });
    chart.timeScale().fitContent();
    return () => { chart.remove(); };
  }, [data, mode]);

  const hasDaily = (data.daily || []).length > 0;
  const btn = (m: typeof mode, label: string, show = true) => (
    <button onClick={() => setMode(m)} style={{ display: show ? undefined : "none" }}
      className={`rounded px-2 py-0.5 text-[12px] ${mode === m ? "bg-[#3d2f1f] text-white" : "bg-[#f5ecd9]"}`}>{label}</button>
  );
  return (
    <div>
      <div className="flex gap-1 mb-1 items-center">
        {btn("area", "分时")}
        {btn("min", "分钟K")}
        {btn("day", "日K", hasDaily)}
        {mode !== "area" && <span className="text-[11px] text-[#a2937c] ml-2">MA5 <i style={{ background: MA5 }} className="inline-block w-3 h-0.5 align-middle" /> MA20 <i style={{ background: MA20 }} className="inline-block w-3 h-0.5 align-middle" /></span>}
      </div>
      <div ref={elRef} style={{ height: 360 }} />
    </div>
  );
}
