/** 轻量 K 线组件（纯 SVG，含 MA20/MA250 均线与 B/S/O 标记）。 */

export interface Marker { t: string; price: number; kind: "B" | "S" | "O"; note?: string }

function sma(values: number[], n: number): (number | null)[] {
  const out: (number | null)[] = [];
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    sum += values[i];
    if (i >= n) sum -= values[i - n];
    out.push(i >= n - 1 ? sum / n : null);
  }
  return out;
}

export default function CandleChart({ bars, height = 320, markers = [] as Marker[], showMA = true }:
                                    { bars: any[]; height?: number; markers?: Marker[]; showMA?: boolean }) {
  if (!bars.length) return <p className="text-sm text-muted-foreground">无数据</p>;
  const W = 900;
  const pad = { l: 50, r: 10, t: 10, b: 20 };
  const iw = W - pad.l - pad.r;
  const ih = height - pad.t - pad.b;
  const highs = bars.map((b) => Number(b.h));
  const lows = bars.map((b) => Number(b.l));
  const max = Math.max(...highs), min = Math.min(...lows);
  const span = max - min || 1;
  const bw = Math.max(1.5, iw / bars.length);
  const y = (v: number) => pad.t + ih - ((v - min) / span) * ih;
  const ticks = [min, (min + max) / 2, max].map((v) => v.toFixed(2));
  return (
    <div className="w-full overflow-x-auto">
      <svg width={W} height={height} className="block">
        {[min, (min + max) / 2, max].map((v, i) => (
          <g key={i}>
            <line x1={pad.l} x2={W - pad.r} y1={y(v)} y2={y(v)} stroke="#888" strokeOpacity={0.25} strokeDasharray="3 3" />
            <text x={4} y={y(v) + 4} fontSize={10} fill="#888">{ticks[i]}</text>
          </g>
        ))}
        {bars.map((b, i) => {
          const x = pad.l + i * bw + bw / 2;
          const up = Number(b.c) >= Number(b.o);
          const color = up ? "#d43a2f" : "#1a9d54";   // 中红涨绿跌
          const o = y(Number(b.o)), c = y(Number(b.c));
          const top = Math.min(o, c), h = Math.max(1, Math.abs(o - c));
          return (
            <g key={i}>
              <line x1={x} x2={x} y1={y(Number(b.h))} y2={y(Number(b.l))} stroke={color} strokeWidth={1} />
              <rect x={x - bw * 0.35} y={top} width={bw * 0.7} height={h} fill={color} />
            </g>
          );
        })}
        {showMA && (() => {
          const closes = bars.map((b) => Number(b.c));
          const defs: [number, string, string][] = [
            [20, "#f59e0b", "MA20"],
            [250, "#8b5cf6", "MA250"],
          ];
          return defs.map(([n, color, name]) => {
            const pts: string[] = [];
            sma(closes, n).forEach((v, i) => {
              if (v == null) return;
              pts.push(`${pad.l + i * bw + bw / 2},${y(v)}`);
            });
            return pts.length > 1 ? (
              <g key={name}>
                <polyline points={pts.join(" ")} fill="none" stroke={color} strokeWidth={1.2} strokeOpacity={0.9} />
                <text x={W - pad.r - 44} y={pad.t + 12 + (n === 20 ? 0 : 12)} fontSize={10} fill={color}>{name}</text>
              </g>
            ) : null;
          });
        })()}
        {markers.map((m, i) => {
          const idx = bars.findIndex((b) => b.t >= m.t);
          if (idx < 0) return null;
          const x = pad.l + idx * bw + bw / 2;
          const yv = y(m.price);
          const color = m.kind === "B" ? "#d43a2f" : m.kind === "S" ? "#1a9d54" : "#7c3aed";
          const below = m.kind !== "S";
          const cy = below ? yv + 12 : yv - 12;
          return (
            <g key={`m${i}`}>
              <circle cx={x} cy={cy} r={7} fill={color} />
              <text x={x} y={cy + 3.5} textAnchor="middle" fontSize={9} fill="#fff">{m.kind}</text>
              <title>{`${m.kind} ${m.price} @ ${m.t}${m.note ? " " + m.note : ""}`}</title>
            </g>
          );
        })}
      </svg>
      <div className="flex justify-between text-[10px] text-muted-foreground" style={{ paddingLeft: pad.l }}>
        <span>{bars[0]?.t?.slice(5, 16)}</span>
        <span>{bars[Math.floor(bars.length / 2)]?.t?.slice(5, 16)}</span>
        <span>{bars[bars.length - 1]?.t?.slice(5, 16)}</span>
      </div>
    </div>
  );
}
