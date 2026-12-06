import { useEffect, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { assistantApi } from "@/lib/assistantApi";
import CandleChart from "@/components/assistant/CandleChart";
import ScorecardPanel from "@/components/assistant/ScorecardPanel";
import { pageWrap, pageTitle, card, cardTitle, btn, btnActive, input, tableHead, muted, badge } from "@/components/assistant/theme";
import TimeShareChart from "@/components/assistant/TimeShareChart";

function NavChart({ navs }: { navs: any[] }) {
  if (!navs?.length) return null;
  const W = 900, H = 120, pad = 8;
  const vals = navs.map((n) => Number(n.nav));
  const max = Math.max(...vals), min = Math.min(...vals), span = max - min || 1;
  const pts = vals.map((v, i) =>
    `${pad + (i / Math.max(1, vals.length - 1)) * (W - 2 * pad)},${H - pad - ((v - min) / span) * (H - 2 * pad)}`).join(" ");
  return (
    <div className={card}>
      <h2 className="mb-1 text-sm font-medium">净值曲线（{navs[0]?.at} ~ {navs[navs.length - 1]?.at}）</h2>
      <p className="mb-1 text-xs text-muted-foreground">max {max.toFixed(0)} · min {min.toFixed(0)} · 最新 {vals[vals.length - 1].toFixed(2)}</p>
      <svg width={W} height={H} className="block">
        <polyline points={pts} fill="none" stroke="#2563eb" strokeWidth={2} />
      </svg>
    </div>
  );
}

export default function ReplayDetailPage() {
  const { runId } = useParams();
  const [sp, setSp] = useSearchParams();
  const tab = sp.get("tab") ?? "live";
  const [exp, setExp] = useState<any>(null);
  const [symbols, setSymbols] = useState<string[]>([]);
  const [activity, setActivity] = useState<{ orders: any[]; signals: any[]; leaks: any[] }>({ orders: [], signals: [], leaks: [] });
  const [symbol, setSymbol] = useState("600176.SH");
  const [day, setDay] = useState("2026-12-04");
  const [chart, setChart] = useState<string>("minute");
  const [bars, setBars] = useState<any[]>([]);
  const [analysis, setAnalysis] = useState<any>(null);
  const timer = useRef<number>();

  const load = () => {
    if (!runId) return;
    assistantApi.experimentActivity(runId).then(setActivity).catch(() => {});
  };
  useEffect(() => {
    if (!runId) return;
    assistantApi.experimentDetail(runId).then((r) => setExp(r.experiment)).catch(() => {});
    assistantApi.klineSymbols().then((r) => setSymbols(r.symbols.map((s) => s.symbol))).catch(() => {});
    assistantApi.experimentAnalysis(runId).then(setAnalysis).catch(() => {});
    load();
    timer.current = window.setInterval(load, 2000);   // 市长视角：2 秒刷新
    return () => window.clearInterval(timer.current);
  }, [runId]);
  useEffect(() => {
    assistantApi.klines(symbol, chart === "minute" ? "akshare_minute" : "akshare_daily", chart === "minute" ? day : undefined)
      .then((r) => setBars(r.bars)).catch(() => setBars([]));
  }, [symbol, day, chart]);

  const navTo = (t: string) => setSp({ tab: t });
  return (
    <div className={pageWrap}>
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-3">
          <Link to="/assistant/replay" className={btn + " px-2"}>← 返回</Link>
          <h1 className={pageTitle}>
          实验 {exp?.label ?? runId?.slice(0, 8)}
            <span className="ml-2 rounded bg-slate-200 px-2 py-0.5 text-xs dark:bg-slate-700">{exp?.status}</span>
          <span className="ml-1 rounded-md bg-[#e7f0e7] px-2 py-0.5 text-xs text-[#3d7a4a]"
            title="证据等级：R1 多区间历史 PIT 模拟——可证明管线/规则/费用，不能证明无偏未来表现">
            R1 历史回放</span>
          </h1>
        </div>
        <span className="font-mono text-xs text-muted-foreground">{exp?.replay_interval}</span>
      </header>
      <nav className="flex flex-wrap gap-1 border-b pb-2">
        {["live", "analysis", "orders", "chart", "scorecard"].map((t) => (
          <button key={t} onClick={() => navTo(t)}
            className={tab === t ? btnActive : btn}>
            {t === "live" ? "实时决策流" : t === "analysis" ? "事件解读"
                : t === "orders" ? "订单持仓" : t === "scorecard" ? "成绩单" : "K线复盘"}</button>
        ))}
      </nav>

      {tab === "live" && (
        <section className="space-y-3">
          <NavChart navs={activity.navs ?? []} />
          <LiveCandle activity={activity} symbols={symbols} />
          <div className={card}>
            <h2 className={cardTitle}>最新信号（含理由）</h2>
            <ul className="space-y-2 text-sm">
              {activity.signals.map((s: any) => (
                <li key={s.signal_id} className="rounded bg-slate-50 p-2 dark:bg-slate-800/40">
                  <span className="mr-2 font-mono text-xs">{s.created_at?.slice(5, 16)}</span>
                  <b>{s.symbol}</b> 方向 {s.direction}
                  {s.status === "observe" && <span className="ml-1 rounded bg-amber-100 px-1 text-xs text-amber-700 dark:bg-amber-900 dark:text-amber-300">已冻结·仅观察</span>}
                  · {s.title}
                  <p className="mt-1 text-xs text-muted-foreground">{s.reasoning}</p>
                </li>
              ))}
              {activity.signals.length === 0 && <li className="text-muted-foreground">暂无信号</li>}
            </ul>
          </div>
          <div className={card}>
            <h2 className={cardTitle}>最新动作（2s 轮询）</h2>
            <ul className="space-y-1 text-sm">
              {activity.orders.map((o: any) => (
                <li key={o.client_order_id}>
                  <span className="mr-2 font-mono text-xs">{o.created_at?.slice(5, 16)}</span>
                  <b>{o.symbol}</b> {o.side === "buy" ? "买入" : "卖出"} {o.quantity}股 @ {o.limit_price}
                  <span className="ml-2 rounded bg-slate-200 px-1 text-xs dark:bg-slate-700">{o.status}</span>
                </li>
              ))}
              {activity.orders.length === 0 && <li className="text-muted-foreground">暂无订单</li>}
            </ul>
          </div>
          {(activity.synthetic_events ?? []).length > 0 && (
            <div className="rounded border border-amber-300 p-3">
              <h2 className="mb-2 text-sm font-medium text-amber-700 dark:text-amber-400">
                合成压力事件（synthetic，与真实历史分开统计）</h2>
              <ul className="space-y-1 text-xs">
                {activity.synthetic_events.map((s: any, i: number) => (
                  <li key={i}>
                    <span className="mr-2 rounded bg-amber-100 px-1 dark:bg-amber-900">{s.kind}</span>
                    <b>{s.symbol}</b> @ {s.visible_at?.slice(5, 16)}
                    <span className="ml-2 text-muted-foreground">{s.payload?.title ?? ""}</span>
                    <span className="ml-1">{s.released ? "✅已释放" : "⏳待释放"}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {activity.leaks.length > 0 && (
            <div className="rounded border border-red-300 p-3">
              <h2 className="mb-2 text-sm font-medium text-red-600">泄漏告警（应为 0）</h2>
              <ul className="text-xs">{activity.leaks.map((l: any) => <li key={l.created_at + l.canary_id}>{l.canary_id}: {l.detail}</li>)}</ul>
            </div>
          )}
        </section>
      )}

      {tab === "analysis" && (
        <section className="space-y-3">
          <div className={card}>
            <h2 className={cardTitle}>LLM 分析总览</h2>
            <p className="text-sm text-[#5c4a33] dark:text-[#d8cbb8]">
              调用 {analysis?.llm_runs ?? 0} 次 · 成功 {analysis?.llm_ok ?? 0} ·
              失败多为输出超 token 被截断（重试一次后留痕，不静默）</p>
          </div>
          {(analysis?.docs ?? []).map((d: any) => (
            <div key={d.doc_id} className={card}>
              <div className="flex flex-wrap items-center gap-2">
                {d.synthetic && <span className="rounded-md bg-[#fbe9d8] px-1.5 text-xs text-[#a05a20]">synthetic</span>}
                <b className="text-sm text-[#3f3324] dark:text-[#e8ddca]">{d.title}</b>
                <span className={muted}>发布 {(d.published_at ?? "").slice(0, 10)} · 可见 {d.visible_at?.slice(5, 16)}</span>
                {d.source_url && <a href={d.source_url} target="_blank" rel="noreferrer" className="text-xs text-[#8a6a1f] underline">原文</a>}
              </div>
              {d.events.map((e: any, i: number) => (
                <p key={i} className="mt-1 text-xs text-[#8d7f6a]">事件：{e.event_type} · {e.importance}</p>
              ))}
              {d.signals.map((sg: any, i: number) => (
                <div key={i} className="mt-1.5 rounded-lg bg-[#faf6ef] p-2.5 text-xs dark:bg-[#2a251e]">
                  <span className={sg.direction > 0 ? "text-[#b0452e]" : sg.direction < 0 ? "text-[#2e7d4f]" : ""}>
                    方向 {sg.direction}</span>
                  <span className="ml-2 text-[#8a6a1f]">置信 {sg.confidence}</span>
                  {sg.status === "observe" && <span className="ml-1 rounded bg-[#f5ecd9] px-1">已冻结·仅观察</span>}
                  <p className="mt-1 text-[#6b5844] dark:text-[#b8a88d]">{sg.reasoning}</p>
                  <p className="mt-0.5 text-[10px] text-[#a2937c]">模型: {sg.model_env}</p>
                </div>
              ))}
              {d.events.length === 0 && d.signals.length === 0 && (
                <p className="mt-1 text-xs text-[#a2937c]">（未经分析或分析失败——见审计）</p>)}
            </div>
          ))}
          {(analysis?.docs ?? []).length === 0 && <p className={muted}>区间内无文档</p>}
          {(analysis?.nightly ?? []).length > 0 && (
            <div className={card}>
              <h2 className={cardTitle}>每日复盘研判（夜间候选 + 深研五要素）</h2>
              <ul className="space-y-1.5 text-xs">
                {analysis.nightly.map((n: any, i: number) => (
                  <li key={i} className="rounded-lg bg-[#faf6ef] p-2 dark:bg-[#2a251e]">
                    <span className="font-mono text-[#8a6a1f]">{n.date}</span>{" "}
                    <b>{n.symbol}</b> #{n.rank}
                    {n.research?.deep_research ? (
                      <span className="block mt-0.5 text-[#6b5844] dark:text-[#b8a88d]">
                        支持：{n.research.deep_research.support ?? "—"} ·
                        反对：{n.research.deep_research.against ?? "—"} ·
                        未知：{n.research.deep_research.unknowns ?? "—"} ·
                        触发：{n.research.deep_research.trigger ?? "—"} ·
                        失效：{n.research.deep_research.invalidation ?? "—"}
                      </span>
                    ) : (
                      <span className="block mt-0.5 text-[#a2937c]">
                        {n.research?.ok === false ? "深研失败（已留痕）" : "（未深研）"}</span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {(analysis?.llm_recent ?? []).length > 0 && (
            <div className={card}>
              <h2 className={cardTitle}>LLM 使用明细（token 去向）</h2>
              <ul className="space-y-1 text-xs">
                {analysis.llm_recent.map((r: any, i: number) => (
                  <li key={i} className="flex flex-wrap gap-2">
                    <span className={muted}>{r.created_at?.slice(5, 19)}</span>
                    <span className="font-mono">{r.purpose}</span>
                    <span className={r.ok ? "text-[#2e7d4f]" : "text-[#b0452e]"}>{r.ok ? "成功" : "失败"}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </section>
      )}

      {tab === "orders" && (
        <div className={card}>
          <h2 className={cardTitle}>订单明细</h2>
          <table className="w-full text-xs">
            <thead><tr className="text-left text-muted-foreground">
              <th>时间</th><th>标的</th><th>方向</th><th>数量</th><th>限价</th><th>状态</th></tr></thead>
            <tbody>
              {activity.orders.map((o: any) => (
                <tr key={o.client_order_id} className="border-t border-[#f0e9dc] dark:border-[#332d24] text-[#4a3f30] dark:text-[#e2d7c3]">
                  <td className="font-mono">{o.created_at?.slice(5, 16)}</td><td>{o.symbol}</td>
                  <td>{o.side === "buy" ? "买入" : "卖出"}</td><td>{o.quantity}</td>
                  <td>{o.limit_price}</td><td>{o.status}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {tab === "scorecard" && (
        <section className="space-y-3">
          {exp && <ScorecardPanel runId={exp.run_id} />}
        </section>
      )}

      {tab === "chart" && (
        <section className="space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <select value={chart} onChange={(e) => setChart(e.target.value)} className={input}>
              <option value="minute">分钟线</option><option value="daily">日线</option>
            </select>
            <select value={symbol} onChange={(e) => setSymbol(e.target.value)} className={input + " font-mono"}>
              {symbols.length === 0 && <option value={symbol}>{symbol}</option>}
              {symbols.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            {chart === "minute" && (
              <input type="date" value={day} onChange={(e) => setDay(e.target.value)} className={input} />
            )}
            <span className="text-xs text-muted-foreground">{bars.length} 根</span>
          </div>
          <div className="rounded border p-2"><CandleChart bars={bars} /></div>
        </section>
      )}
    </div>
  );
}


function LiveCandle({ activity, symbols }: { activity: any; symbols: string[] }) {
  const [symbol, setSymbol] = useState("600176.SH");
  const [bars, setBars] = useState<any[]>([]);
  const [analysis, setAnalysis] = useState<any>(null);
  const vnow: string | undefined = activity?.virtual_now;
  useEffect(() => {
    if (!vnow) { setBars([]); return; }
    const day = vnow.slice(0, 10);
    assistantApi.klines(symbol, "akshare_minute", day, vnow)
      .then((r) => setBars(r.bars)).catch(() => setBars([]));
  }, [vnow, symbol]);
  const markers = (activity?.orders ?? [])
    .filter((o: any) => o.symbol === symbol && o.limit_price)
    .map((o: any) => ({
      t: o.created_at, price: Number(o.limit_price),
      kind: o.side === "buy" ? "B" : "S",
      note: `${o.quantity}股 ${o.status}`,
    }));
  return (
    <div className={card}>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-sm">
        <h2 className="font-medium">直播分时</h2>
        <select value={symbol} onChange={(e) => setSymbol(e.target.value)} className={input + " font-mono"}>
          {symbols.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <span className="font-mono text-xs text-muted-foreground">
          {vnow ? `虚拟时间 ${vnow.slice(5, 16)}` : "回放未在运行"}
        </span>
        <span className="text-xs text-muted-foreground">{bars.length} 根已走出的 bar</span>
        {(() => {
          if (bars.length < 25) return null;
          const closes = bars.map((b: any) => Number(b.c));
          const last = closes[closes.length - 1];
          const ma20 = closes.slice(-20).reduce((a: number, b: number) => a + b, 0) / 20;
          const lo = Math.min(...closes), hi = Math.max(...closes);
          const pos = hi > lo ? ((last - lo) / (hi - lo) * 100).toFixed(0) : "—";
          return (
            <span className="text-xs">
              <span className={last >= ma20 ? "text-red-600" : "text-green-600"}>
                {last >= ma20 ? "MA20上方" : "MA20下方"}</span>
              <span className="ml-2 text-muted-foreground">区间位置 {pos}%</span>
            </span>
          );
        })()}
      </div>
      {vnow ? <TimeShareChart bars={bars} markers={markers} /> : <p className="text-sm text-muted-foreground">等 runner 写入虚拟时钟后开始直播（2s 轮询）</p>}
    </div>
  );
}
