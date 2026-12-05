/** 分时折线图（同花顺风格）：固定 240 格、均价线可选、悬浮显示时间/价格/涨跌幅。 */
import { useMemo, useState } from "react";

export interface TSMarker { t: string; price: number; kind: "B" | "S"; note?: string }

/** 交易时间 → 分时图槽位（0~239）：09:30-11:30 → 0~119，13:00-15:00 → 120~239 */
export function timeToSlot(iso: string): number {
  const hm = iso.slice(11, 16);
  const [h, m] = hm.split(":").map(Number);
  const mins = h * 60 + m;
  if (mins <= 11 * 60 + 30) return Math.max(0, Math.min(119, mins - 9 * 60 - 30));
  return Math.max(120, Math.min(239, mins - 13 * 60 + 120));
}

export default function TimeShareChart({ bars, height = 260, markers = [] as TSMarker[] }:
                                       { bars: any[]; height?: number; markers?: TSMarker[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const W = 900, padL = 56, padR = 56, padT = 12, padB = 22;
  const iw = W - padL - padR, ih = height - padT - padB;
  const data = useMemo(() => {
    const slots: (any | null)[] = new Array(240).fill(null);
    for (const b of bars) slots[timeToSlot(b.t)] = b;
    return slots;
  }, [bars]);
  const closes = data.filter(Boolean).map((b) => Number(b.c));
  if (!closes.length) return <p className="text-sm text-muted-foreground">无数据</p>;
  const first = Number(data.find(Boolean)!.o);
  const max = Math.max(...closes, first), min = Math.min(...closes, first);
  const span = max - min || 1;
  const y = (v: number) => padT + ih - ((v - min) / span) * ih;
  const x = (slot: number) => padL + (slot / 239) * iw;
  const pts: string[] = [];
  let lastSlot = -1;
  data.forEach((b, i) => {
    if (b) { pts.push(`${x(i)},${y(Number(b.c))}`); lastSlot = i; }
  });
  // 只画到最后一根已知 bar，不延伸（休市段的空档自然留空）
  const pct = (v: number) => ((v - first) / first * 100).toFixed(2) + "%";
  const pctY = (v: number) => ((v - first) / first * 100);
  const rightTicks = [max, (max + min) / 2, min];
  return (
    <div className="relative w-full" onMouseLeave={() => setHover(null)}>
      <svg width={W} height={height} className="block"
        onMouseMove={(e) => {
          const rect = (e.currentTarget as SVGSVGElement).getBoundingClientRect();
          const slot = Math.round(((e.clientX - rect.left - padL) / iw) * 239);
          setHover(Math.max(0, Math.min(239, slot)));
        }}>
        {/* 昨收参考线（用首根开盘价近似） */}
        <line x1={padL} x2={W - padR} y1={y(first)} y2={y(first)} stroke="#888" strokeDasharray="4 4" strokeOpacity={0.5} />
        {[max, (max + min) / 2, min].map((v, i) => (
          <g key={i}>
            <line x1={padL} x2={W - padR} y1={y(v)} y2={y(v)} stroke="#888" strokeOpacity={0.15} />
            <text x={6} y={y(v) + 4} fontSize={10} fill="#888">{v.toFixed(2)}</text>
            <text x={W - padR + 6} y={y(v) + 4} fontSize={10}
              fill={pctY(v) >= 0 ? "#d43a2f" : "#1a9d54"}>{pct(v)}</text>
          </g>
        ))}
        <polyline points={pts.join(" ")} fill="none" stroke="#2563eb" strokeWidth={1.6} />
        {/* 买卖点标记 */}
        {markers.map((m, i) => {
          const s = timeToSlot(m.t);
          const cy = y(m.price);
          const color = m.kind === "B" ? "#d43a2f" : "#1a9d54";
          return (
            <g key={`m${i}`}>
              <path d={`M ${x(s)} ${cy - 10} l 6 8 h -12 z`} fill={color} transform={m.kind === "S" ? `rotate(180 ${x(s)} ${cy - 6})` : ""} />
              <title>{`${m.kind} ${m.price} @ ${m.t.slice(11, 16)}${m.note ? " " + m.note : ""}`}</title>
            </g>
          );
        })}
        {/* 十字光标 */}
        {hover !== null && data[hover] && (
          <g>
            <line x1={x(hover)} x2={x(hover)} y1={padT} y2={padT + ih} stroke="#333" strokeOpacity={0.4} />
            <circle cx={x(hover)} cy={y(Number(data[hover].c))} r={3.5} fill="#2563eb" />
          </g>
        )}
        <text x={padL} y={height - 6} fontSize={10} fill="#888">09:30</text>
        <text x={padL + iw / 2 - 14} y={height - 6} fontSize={10} fill="#888">11:30/13:00</text>
        <text x={W - padR - 28} y={height - 6} fontSize={10} fill="#888">15:00</text>
      </svg>
      {hover !== null && data[hover] && (
        <div className="pointer-events-none absolute rounded border bg-white px-2 py-1 text-xs shadow dark:bg-slate-900"
          style={{ left: Math.min(x(hover) + 12, W - 190), top: 8 }}>
          <div className="font-mono">{data[hover].t.slice(11, 16)}</div>
          <div>价格 <b>{Number(data[hover].c).toFixed(2)}</b></div>
          <div>涨幅 <b style={{ color: pctY(Number(data[hover].c)) >= 0 ? "#d43a2f" : "#1a9d54" }}>{pct(Number(data[hover].c))}</b></div>
          <div className="text-muted-foreground">量 {data[hover].v}</div>
        </div>
      )}
    </div>
  );
}
