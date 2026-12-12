import SymbolChart from "@/components/SymbolChart";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
// ChatPanel 见文件底部
import { assistantApi } from "@/lib/assistantApi";

/** 实时工作台 v4（v41）：内部 Tabs —— 总览 / 持仓与收益（双账户+饼图+K线买卖点）/ 它看好的 */

function fmt(n: any) {
  if (n === null || n === undefined) return "—";
  const v = Number(n);
  return isNaN(v) ? String(n) : v.toLocaleString("zh-CN");
}

function NavCurve({ points, h = 120 }: { points: { day: string; nav: string }[]; h?: number }) {
  if (!points || points.length < 2)
    return <div className="text-xs text-ink-faint py-8 text-center">NAV 数据将从开盘后积累（当前 {points?.length ?? 0} 个点）</div>;
  const vals = points.map((p) => Number(p.nav));
  const min = Math.min(...vals), max = Math.max(...vals), span = max - min || 1;
  const W = 640;
  const path = points.map((p, i) => {
    const x = (i / (points.length - 1)) * W;
    const y = h - ((Number(p.nav) - min) / span) * (h - 14) - 7;
    return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
  const up = vals[vals.length - 1] >= vals[0];
  return (
    <svg viewBox={`0 0 ${W} ${h}`} className="w-full" style={{ height: h }}>
      <path d={path} fill="none" stroke={up ? "#2e7d4f" : "#b0452e"} strokeWidth="2" />
    </svg>
  );
}

function Pie({ items, size = 150 }: { items: { label: string; value: number }[]; size?: number }) {
  const total = items.reduce((s, i) => s + i.value, 0) || 1;
  const colors = ["#b0452e", "#8a6a1f", "#2e7d4f", "#5b7a99", "#a2937c", "#7a5ba8"];
  let acc = 0;
  const R = size / 2, C = 2 * Math.PI * (R - 12);
  return (
    <div className="flex items-center gap-3">
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`}>
        <g transform={`rotate(-90 ${R} ${R})`}>
          {items.map((it, i) => {
            const frac = it.value / total;
            const dash = `${frac * C} ${C}`;
            const el = (
              <circle key={i} cx={R} cy={R} r={R - 12} fill="none"
                stroke={colors[i % colors.length]} strokeWidth="20"
                strokeDasharray={dash} strokeDashoffset={-acc * C} />
            );
            acc += frac;
            return el;
          })}
        </g>
        <text x={R} y={R - 2} textAnchor="middle" className="text-sm font-bold" fill="#3d2f1f">{(total).toFixed(0)}</text>
        <text x={R} y={R + 12} textAnchor="middle" className="text-xs" fill="#a2937c">总成本</text>
      </svg>
      <ul className="text-[13px] space-y-0.5">
        {items.map((it, i) => (
          <li key={i} className="flex items-center gap-1">
            <span className="inline-block w-2.5 h-2.5 rounded-sm" style={{ background: colors[i % colors.length] }} />
            <span>{it.label}</span>
            <span className="text-ink-faint ml-1">{((it.value / total) * 100).toFixed(0)}%</span>
          </li>
        ))}
      </ul>
    </div>
  );
}


const SEEN_KEY = "ma_seen_files";
function useSeen() {
  const [seen, setSeen] = useState<Set<string>>(() => {
    try { return new Set(JSON.parse(localStorage.getItem(SEEN_KEY) || "[]")); } catch { return new Set(); }
  });
  const mark = (id: string) => setSeen((s) => {
    const n = new Set(s); n.add(id);
    localStorage.setItem(SEEN_KEY, JSON.stringify([...n]));
    return n;
  });
  return [seen, mark] as const;
}

type Tab = "overview" | "portfolio" | "picks";
const ACCOUNTS = [
  { id: "advisor_portfolio", label: "它的模拟盘" },
  { id: "real", label: "我的真实账户" },
];

export default function LiveWorkbenchPage() {
  console.log('[lw-build v240-ledger');
  const [tab, setTab] = useState<Tab>("overview");
  const [data, setData] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [watchSym, setWatchSym] = useState("");
  const [showReset, setShowReset] = useState(false);
  const [intelTab, setIntelTab] = useState("cards");
  const [askQ, setAskQ] = useState("");
  const [askAns, setAskAns] = useState("");
  const [askEv, setAskEv] = useState<string[]>([]);
  const [askBusy, setAskBusy] = useState(false);
  const [resetReason, setResetReason] = useState("");
  const [resetCash, setResetCash] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [issueTitle, setIssueTitle] = useState("");
  const [account, setAccount] = useState<string>(
    () => sessionStorage.getItem("lw_account") || "advisor_portfolio"
  );
  useEffect(() => { sessionStorage.setItem("lw_account", account); }, [account]);
  const [chartSym, setChartSym] = useState("");
  const [chart, setChart] = useState<any>(null);
  const [realOv, setRealOv] = useState<any>(null);
  const [navRange, setNavRange] = useState<"1M" | "3M" | "6M" | "ALL">("3M");
  const [newPrincipal, setNewPrincipal] = useState("");
  const [seen, markSeen] = useSeen();
  const timer = useRef<any>(null);

  // v173：无条件每 8s 随 dashboard 一起拉 overview（原 account 守卫版在部署 bundle 中
  // 从未发出请求且静默跳过——realOv 恒 null 显示兜底 100000 的实案）。失败必须可见：
  const refreshRealOv = () => {
    assistantApi.liveRealOverview?.().then((d) => {
      if (d && d.principal !== undefined) {
        setRealOv(d);
      } else {
        console.error('[lw] overview 响应异常', d);
      }
    }).catch((e) => console.error('[lw] overview 拉取失败', e));
  };
  const load = () => {
    assistantApi.liveDashboard().then((d) => setData(d)).catch((e) => setErr(String(e)));
    refreshRealOv();
  };
  useEffect(() => {
    load();
    timer.current = setInterval(load, 8000);
    return () => clearInterval(timer.current);
  }, []);

  useEffect(() => { refreshRealOv(); }, [account, tab]);
  useEffect(() => {
    if (tab === "portfolio" && chartSym) {
      assistantApi.liveChart(chartSym, account).then(setChart).catch(() => setChart(null));
    }
  }, [tab, chartSym, account]);

  if (err) return <p className="text-xs text-verm p-4">工作台加载失败: {err}</p>;
  if (!data) return <p className="text-xs text-ink-faint p-4">实时工作台连接中…</p>;

  const u = data.usage || { today: {}, total: {} };
  const paper = data.paper || { nav_curve: [], positions: [], recent_fills: [] };
  const board = data.board || { theses: [], pinned_notes: [], premarket: [] };
  const isReal = account === "real";
  const initCash = isReal ? Number(realOv?.principal || 100000)
                          : Number(paper.initial_cash || 100000);
  const lastNav = isReal ? Number(realOv?.total_asset || 0)
                : paper.nav_curve?.length ? Number(paper.nav_curve[paper.nav_curve.length - 1].nav) : null;
  const pnl = (!isReal && lastNav !== null) ? ((lastNav - initCash) / initCash * 100) : null;
  const realCash = isReal ? Number(realOv?.cash || 0) : null;
  const realMv = isReal ? Number(realOv?.market_value || 0) : null;
  const realPositions = isReal ? (realOv?.positions || []) : [];
  const viewPositions = isReal ? realPositions : (paper.positions || []);
  const pieItems = viewPositions.map((p: any) => ({
    label: p.name ? `${p.name}` : p.symbol,
    value: Number(p.value ?? p.market_value ?? (Number(p.quantity) * Number(p.avg_cost || p.cost_price || 0))) || 0,
  }));

  const card = "pt-3 min-w-0 border-t-2 border-ink/70"   // v234 大报：废除卡片盒，顶墨线分区;
  const big = "text-2xl stat-num font-bold tabular-nums leading-tight";
  const label = "text-[13px] text-ink-faint mb-1";
  const listBox = "mt-2 space-y-1 max-h-44 overflow-y-auto pr-1 text-[12px]";
  const tabCls = (t: Tab) =>
    `px-4 py-1.5 text-[13px] font-serif tracking-wide border-b-2 -mb-px transition-colors ${
      tab === t
        ? "border-ink text-ink font-bold"
        : "border-transparent text-ink-faint hover:text-ink hover:border-line-strong"}`;

  const addNote = () => {
    if (!note.trim()) return;
    assistantApi.liveAddNote({ content: note, pinned: true }).then(() => { setNote(""); setMsg("便签已贴上"); load(); });
  };
  const addWatch = () => {
    if (!watchSym.trim()) return;
    assistantApi.liveAddWatch({ symbol: watchSym }).then(() => { setWatchSym(""); load(); });
  };
  const doReset = () => {
    if (!resetReason.trim()) { setMsg("重置必须填写原因"); return; }
    const body: any = { account: "advisor_portfolio", reason: resetReason };
    if (resetCash.trim()) body.initial_cash = resetCash.trim();
    assistantApi.liveReset(body).then((r: any) => {
      setMsg(`已重置：${r.archived_account} 封存，收口 ${r.chains_closed} 条链`);
      setShowReset(false); setResetReason(""); setResetCash(""); load();
    });
  };

  return (
    <div className="p-5 space-y-4 w-full" style={{ maxWidth: "1500px" }}>
      <div className="flex items-center gap-3 flex-wrap">
        {/* v234 对开财经大报 · 报头（nav 迁入资讯带） */}
        <header className="text-center w-full animate-rise">
          <div className="flex items-end justify-between text-[11px] text-ink-faint">
            <span>个人投顾内参 · 研究辅助</span>
            <span className="flex items-center gap-2">第{Math.floor((Date.now() - new Date(2026, 10, 1).getTime()) / 864e5) + 1} 期<span className="rounded bg-verm-wash px-1.5 py-0.5 text-[10px] text-verm">真实自动交易已禁用</span></span>
          </div>
          <h1 className="mt-1 text-4xl md:text-5xl leading-none" style={{ letterSpacing: "0.12em" }}>实时工作台</h1>
          <div className="mt-2 text-[11px] tracking-[0.35em] text-ink-faint">YURITRADE · 数字账房</div>
          <div className="mt-3 border-y-4 border-double border-ink py-1.5 flex items-center justify-between gap-3 text-xs flex-wrap">
            <span className="text-ink-soft">{new Date().toLocaleDateString("zh-CN", { dateStyle: "full" })}</span>
            
            {msg ? <span className="text-verm">{msg}</span> : null}
            <div className="flex gap-0.5">
          {(["overview", "intel", "portfolio", "picks"] as Tab[]).map((t) => (
            <button key={t} onClick={() => setTab(t)} className={tabCls(t)}>
              {t === "overview" ? "总览" : t === "intel" ? "情报" : t === "audit" ? "审计" : t === "portfolio" ? "持仓与收益" : "它看好的"}
            </button>
          ))}
        </div>
          </div>
        </header>

      </div>

      {tab === "audit" && (
        <div className="max-w-4xl mx-auto space-y-6">
          <section>
            <section>
            <h3 className="text-base font-semibold mb-2">数据健康</h3>
            {(data.data_health?.bars?.length ?? 0) > 0 ? (
              <div className="text-sm leading-6 mb-3">
                <div className="flex gap-3 border-b border-line py-1 text-ink-faint text-xs">
                  <span className="w-36">标的</span><span className="w-24">最新 bar</span>
                  <span className="w-20">年龄</span><span className="w-16">今日</span><span>缺口</span>
                </div>
                {data.data_health.bars.slice(0, 12).map((b: any) => (
                  <div key={b.symbol} className="flex gap-3 border-b border-line py-1">
                    <span className="w-36 stat-num">{b.symbol}</span>
                    <span className="w-24 stat-num text-ink-faint">{b.latest}</span>
                    <span className={"w-20 stat-num " + ((b.age_min ?? 0) > 30 ? "text-verm" : (b.age_min ?? 0) > 10 ? "text-gold" : "text-pine")}>{b.age_min ?? "—"}分</span>
                    <span className="stat-num">{b.today}{b.expected ? <span className="text-ink-faint">/{b.expected}</span> : null}</span>
                    <span className={"stat-num " + ((b.gap ?? 0) > 0 ? "text-verm font-bold" : "text-pine")}>{(b.expected ?? 0) > 0 ? (b.gap ?? 0) : "—"}</span>
                  </div>
                ))}
              </div>
            ) : <div className="text-sm text-ink-faint mb-3">近两日无分钟 bar 记录</div>}
            <div className="grid grid-cols-2 md:grid-cols-5 gap-2 text-sm mb-3">
              {(data.data_health?.slots ?? []).map((s: any) => (
                <div key={s.action} className="border border-line px-2 py-1.5">
                  <div className="text-xs text-ink-faint">{s.label}</div>
                  <div className="stat-num font-bold">{s.today} <span className="text-[10px] font-normal text-ink-faint">{s.latest}</span></div>
                </div>
              ))}
            </div>
            <div className="flex gap-2 flex-wrap text-xs mb-3">
              {(data.data_health?.sources ?? []).map((s: any) => (
                <span key={s.adapter} className="border border-line px-2 py-1">
                  {s.adapter} <span className="stat-num font-bold">{s.today}</span>
                </span>
              ))}
              {(data.data_health?.sources?.length ?? 0) === 0 && <span className="text-ink-faint">今日无发现条目</span>}
            </div>
            {data.data_health?.universe ? (
              <div className="text-xs text-ink-faint">
                宇宙 {data.data_health.universe.instruments} 只 · 已映射板块 {data.data_health.universe.with_sector} · 今日候选 {data.data_health.universe.candidates_today}
              </div>
            ) : null}
          </section>
          <section>
            <h3 className="text-base font-semibold mb-2">今日漏斗</h3>
            <div className="text-sm leading-6">
              {data.pipeline ? Object.entries(data.pipeline.stages || {}).map(([k, v]: [string, any]) => (
                <div key={k} className="flex gap-3 border-b border-card py-1">
                  <span className="w-44 text-ink-faint">{k}</span>
                  <span className={v == null ? "text-ink-faint" : "font-medium"}>{v == null ? "— 未采集" : v}</span>
                </div>
              )) : <div className="text-ink-faint">无数据</div>}
            </div>
          </section>
          <section>
            <h3 className="text-base font-semibold mb-2">审计动作时间线（最近 30 条）</h3>
            {(data.audit_trail || []).map((r: any, i: number) => (
              <div key={i} className="text-sm leading-6 border-b border-card py-1 flex gap-2 min-w-0">
                <span className="text-ink-faint shrink-0">{r.at}</span>
                <span className="text-ink-soft shrink-0">{r.actor}</span>
                <span className="font-medium shrink-0">{r.action}</span>
                <span className="text-ink-faint truncate">{r.detail}</span>
              </div>
            ))}
          </section>
        </div>
      )}
      {tab === "intel" && (
        <div className="max-w-3xl mx-auto">
          <div className="flex gap-1 mb-4 border-b border-line sticky top-0 z-20" style={{ backgroundColor: "inherit" }}>
            {([["briefs","简报"],["cards","解读卡"],["signals","信号"],["issues","议题"],["hypotheses","假设"],["discovery","发现流"]] as [string,string][]).map(([id, label]) => (
              <button key={id} onClick={() => setIntelTab(id)}
                className={"px-3 py-1.5 text-sm rounded-t " + (intelTab === id ? "bg-ink-soft text-white" : "text-ink-faint hover:bg-card")}>
                {label}
              </button>
            ))}
          </div>
          {intelTab === "briefs" && <section>
            <h3 className="text-base font-semibold mb-2">简报</h3>
            {(data.briefings || []).length === 0 && <div className="text-sm text-ink-faint">暂无简报</div>}
            {(data.briefings || []).slice(0, 10).map((b: any) => (
              <article key={b.notif_id} className="mb-4 pb-4 border-b border-wash">
                <div className="text-sm text-ink-faint">{b.created_at} · {b.status}</div>
                <h4 className="text-base font-medium mt-1">{b.title}</h4>
                <p className="text-sm leading-6 whitespace-pre-wrap mt-1">{b.body}</p>
              </article>
            ))}
          </section>}
          {intelTab === "cards" && <section>
            <h3 className="text-base font-semibold mb-2">解读卡</h3>
            {(data.cards || []).length === 0 && <div className="text-sm text-ink-faint">暂无解读卡</div>}
            {(data.cards || []).map((c: any) => (
              <article key={c.card_id} className="mb-4 pb-4 border-b border-wash">
                <div className="text-sm text-ink-faint">{c.created_at} · <span className={c.importance === "critical" ? "text-verm-deep font-bold" : c.importance === "high" ? "text-gold-warm font-medium" : ""}>{c.importance}</span>{c.wake_status !== "archive" ? <span className="text-verm-deep font-medium"> · 已唤醒</span> : ""}</div>
                <h4 className={"text-base mt-1 font-semibold " + (c.importance === "critical" ? "text-verm-deep" : c.importance === "high" ? "text-gold" : "text-ink")}>{c.theme}</h4>
                <p className="text-sm leading-6 mt-1">{c.what}</p>
                {c.why && <p className="text-sm leading-6 text-gold mt-1">影响：{c.why}</p>}
                {c.watch && <p className="text-sm leading-6 text-pine mt-1">盯：{c.watch}</p>}
              </article>
            ))}
          </section>}
          {intelTab === "signals" && <section>
            <h3 className="text-base font-semibold mb-2">信号（消息×候选碰撞）</h3>
            {(data.signals || []).length === 0 && <div className="text-sm text-ink-faint">暂无信号</div>}
            {(data.signals || []).map((sg: any) => (
              <div key={sg.signal_id} className="text-sm leading-6 py-1.5 border-b border-card">
                <span className={sg.importance === "critical" ? "text-verm-deep font-bold" : "text-gold-warm font-medium"}>{sg.importance}</span>{" "}
                <span className="font-medium">{sg.symbol}</span>
                <span className="text-ink-faint">（候选#{sg.candidate_rank}）</span>{" "}
                {sg.title}
              </div>
            ))}
          </section>}
          {intelTab === "issues" && <section>
            <div className="flex items-center justify-between mb-2">
              <h3 className="text-base font-semibold">议题（跨日跟踪）</h3>
              <div className="flex items-center gap-1">
                <input value={issueTitle} onChange={(e) => setIssueTitle(e.target.value)}
                  onKeyDown={(e) => { if (e.key === "Enter" && issueTitle.trim()) { assistantApi.liveCreateIssue({ title: issueTitle.trim() }).then(() => { setMsg("已立项：" + issueTitle.trim()); setIssueTitle(""); load(); }); } }}
                  placeholder="议题标题，回车立项" className="text-xs px-2 py-1 rounded border border-line-strong bg-white w-44 focus:outline-none focus:border-ink-soft" />
                <button disabled={!issueTitle.trim()} onClick={() => {
                  assistantApi.liveCreateIssue({ title: issueTitle.trim() }).then(() => { setMsg("已立项：" + issueTitle.trim()); setIssueTitle(""); load(); });
                }} className="text-xs px-2 py-1 rounded bg-ink-soft text-white hover:bg-ink-soft disabled:opacity-40">➕ 立项</button>
              </div>
            </div>
            {(data.issues || []).length === 0 && <div className="text-sm text-ink-faint">暂无论题（position_risk 卡 / 同主题≥2 卡 / critical 自动立项，或点右上手动立项）</div>}
            {(data.issues || []).map((it: any) => (
              <article key={it.issue_id} className="mb-4 pb-4 border-b border-wash">
                <div className="text-sm text-ink-faint">{it.week_bucket} · {it.status === "monitoring" ? "跟踪中" : it.status === "resolved" ? "✅ 已结案" : it.status === "stale" ? "⌛ 无进展结案" : it.status}{it.calibration ? ` · 校准=${it.calibration.calibration}(${Math.round((it.calibration.hit_rate || 0) * 100)}%)` : ""}</div>
                <h4 className="text-base font-semibold mt-1">{it.title}</h4>
                {it.summary && <div className="mt-1 text-sm leading-6 bg-card border border-wash rounded p-2">
                  <span className="text-ink-faint text-xs">摘要 v{it.summary.version}{it.summary_versions > 1 ? `（共${it.summary_versions}版）` : ""}：</span>{it.summary.content}
                  {it.summary.what_changed && <div className="text-xs text-ink-faint mt-1">Δ {it.summary.what_changed}</div>}
                </div>}
                <div className="mt-1 space-y-0.5">
                  {(it.nodes || []).map((n: any, j: number) => (
                    <div key={j} className="text-sm">
                      <span className={n.done ? "text-pine" : "text-ink-faint"}>{n.done ? "✓" : "○"}</span>{" "}
                      <span className={n.done ? "" : "text-ink-faint"}>{n.definition}</span>
                    </div>
                  ))}
                </div>
                {(it.evidence || []).length > 0 && <div className="mt-2">
                  <div className="text-xs text-ink-faint mb-1">证据队列（{it.evidence.length}）</div>
                  <div className="max-h-40 overflow-y-auto space-y-1">
                    {it.evidence.map((e: any, j: number) => (
                      <div key={j} className="text-xs leading-5 border-l-2 border-line-strong pl-2">
                        <span className="text-ink-faint">{e.added_at}</span>{" "}{e.title}
                        {e.node_name ? <span className="text-pine"> →{e.node_name}</span> : ""}
                      </div>
                    ))}
                  </div>
                </div>}
              </article>
            ))}
          </section>}
          {intelTab === "hypotheses" && <section>
            <h3 className="text-base font-semibold mb-2">假设（经验登记册）</h3>
            {(data.hypotheses || []).length === 0 && <div className="text-sm text-ink-faint">暂无——在"问 Trader"框说"我认为/我觉得/经验…"自动登记</div>}
            {(data.hypotheses || []).map((hz: any) => (
              <article key={hz.hypothesis_id} className="mb-3 pb-3 border-b border-wash">
                <div className="text-sm text-ink-faint">{hz.created_at} · 把握 {hz.confidence}{hz.resolve_by ? ` · ${hz.resolve_by}前验证` : ""}</div>
                <h4 className="text-sm font-semibold mt-0.5">{hz.title}</h4>
                <p className="text-sm leading-6 text-ink-soft">{hz.claim}</p>
                {hz.brier != null && <p className="text-sm">判定：{hz.outcome} · Brier <span className={parseFloat(hz.brier) < 0.25 ? "text-pine font-medium" : "text-verm-deep font-medium"}>{hz.brier}</span></p>}
              </article>
            ))}
          </section>}
          {intelTab === "discovery" && <section>
            <h3 className="text-base font-semibold mb-2">发现流</h3>
            {(data.discovery || []).map((d: any) => (
              <div key={d.discovery_id} className="text-sm leading-6 py-1 border-b border-card">
                <span className="text-ink-faint">{d.local_ts}</span>{" "}
                <span className={d.adapter_id === "l2_flash" ? "text-ink-soft" : "text-gold-warm"}>{d.adapter_id === "l2_flash" ? "快讯" : d.adapter_id === "dailyhot" ? "热榜" : "社交"}</span>{" "}
                {d.canonical_url ? <a href={d.canonical_url} target="_blank" rel="noreferrer" className="hover:underline">{d.title}</a> : d.title}
              </div>
            ))}
          </section>}
          <button title="回到顶部" onClick={() => {
              window.scrollTo({ top: 0, behavior: "smooth" });
              document.querySelectorAll(".overflow-auto, .overflow-y-auto").forEach((el) =>
                el.scrollTo({ top: 0, behavior: "smooth" }));
            }}
            className="fixed bottom-6 right-6 z-30 w-10 h-10 rounded-full bg-ink-soft text-white shadow-lg hover:bg-ink-soft text-lg">↑</button>
        </div>
      )}
      {tab === "overview" && (
        <>
          {/* v234 行情条：横栏六目，竖发丝线分隔 */}
          <div className="mb-5">
            <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 divide-x divide-line border-b border-line pb-3">
              {[
                ["今日 token", fmt((u.today?.tokens_in ?? 0) + (u.today?.tokens_out ?? 0)), `入 ${fmt(u.today?.tokens_in)} / 出 ${fmt(u.today?.tokens_out)}`],
                ["总 token", fmt((u.total?.tokens_in ?? 0) + (u.total?.tokens_out ?? 0)), `入 ${fmt(u.total?.tokens_in)} / 出 ${fmt(u.total?.tokens_out)}`],
                ["Trader 唤醒", fmt(u.today?.wakes), `今日 / 累计 ${fmt(u.total?.wakes)}`],
                ["Trader 行动", fmt(u.today?.actions), `今日 / 累计 ${fmt(u.total?.actions)}`],
                ["LLM 调用", fmt(u.today?.calls), `今日 · ¥${u.today?.cost ?? 0}`],
                ["累计成本", `¥${u.total?.cost ?? 0}`, `${fmt(u.total?.calls)} 次调用`],
              ].map(([t, v, s]: any) => (
                <div key={t} className="px-3 py-1 first:pl-0">
                  <div className="text-[10px] tracking-[0.2em] text-ink-faint">{t}</div>
                  <div className="stat-num text-xl font-bold leading-tight">{v}</div>
                  <div className="text-[10px] text-ink-faint">{s}</div>
                </div>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-[1fr_2fr] gap-6 items-start">
            <aside className="space-y-6 lg:sticky lg:top-4 min-w-0">
              <div className={card}>
              <strong>Trader 与模拟盘在做什么</strong>
              <div className="mt-1 space-y-1 max-h-44 overflow-y-auto text-[12px]">
                {(data.activity?.wakes || []).filter((w: any) => w.kind !== "scheduler").slice(0, 6).map((w: any, i: number) => (
                  <div key={i} className="min-w-0">
                    <span className="text-ink-faint">{String(w.bar_ts || "").slice(6)}</span>{" "}
                    <span className="font-medium">{w.symbol}</span> <span className="text-gold">{w.wake_reason}</span>
                  </div>
                ))}
                {(data.activity?.wakes || []).filter((w: any) => w.kind !== "scheduler").length === 0 &&
                  <div className="text-ink-faint">无 Trader 唤醒（调度心跳已折叠至活动流水）</div>}
                <div className="text-ink-faint">今日漏斗 feature_ready {fmt(data.pipeline?.stages?.feature_ready)} / trigger {fmt(data.pipeline?.stages?.trigger)} / order {fmt(data.pipeline?.stages?.order)}</div>
              </div>
            </div>
              <div className={card}>
              <strong className="text-[13px]">Trader 活动流水</strong>
              <details open className="mt-2">
                <summary className="text-[13px] text-ink-faint cursor-pointer">唤醒 {data.activity?.wakes?.length ?? 0} 次（最近）</summary>
                <div className="mt-1 space-y-1 max-h-32 overflow-y-auto pr-1 text-[12px]">
                  {(data.activity?.wakes || []).map((w: any, i: number) => (
                    <div key={i} className={"min-w-0" + (w.kind === "scheduler" ? " opacity-50" : "")}>
                      <span className="text-ink-faint text-xs">{String(w.bar_ts || w.created_at || "").slice(5, 16)}</span>{" "}
                      <span className="font-medium">{w.kind === "scheduler" ? "（调度心跳）" : w.symbol}</span>{" "}
                      <span className="text-gold">{w.kind === "scheduler" ? "本时段无实质变化" : w.wake_reason}</span>
                    </div>
                  ))}
                  {(data.activity?.wakes || []).length === 0 && <div className="text-ink-faint">暂无唤醒（上游今日：发现 {data.pipeline?.stages?.discovery_saved ?? "-"} / 唤醒 {data.pipeline?.stages?.wake ?? "-"} / Trader 调用 {data.pipeline?.stages?.actual_agent_call ?? "-"}）</div>}
                </div>
              </details>
              <details className="mt-2">
                <summary className="text-[13px] text-ink-faint cursor-pointer">行动/审议 {data.activity?.decisions?.length ?? 0} 次</summary>
                <div className="mt-1 space-y-1 max-h-32 overflow-y-auto pr-1 text-[12px]">
                  {(data.activity?.decisions || []).map((d: any, i: number) => (
                    <div key={i} className="min-w-0">
                      <span className="text-ink-faint text-xs">{String(d.as_of || "").slice(5, 16)}</span>{" "}
                      <span className="font-medium">{d.symbol ?? "?"}</span>{" "}
                      <span className={d.status === "SUPERSEDED" ? "text-ink-faint" : "text-pine"}>{d.status}</span>
                    </div>
                  ))}
                  {(data.activity?.decisions || []).length === 0 && <div className="text-ink-faint">暂无审议（上游今日：EntryPlan {data.pipeline?.stages?.entry_plan ?? "-"} / 订单 {data.pipeline?.stages?.order ?? "-"} / 候选 {data.pipeline?.stages?.candidate ?? "-"}）</div>}
                </div>
              </details>
              <details className="mt-2">
                <summary className="text-[13px] text-ink-faint cursor-pointer">心里话（否决/翻转眼理由）</summary>
                <div className="mt-1 space-y-1 max-h-28 overflow-y-auto pr-1 text-[12px]">
                  {data.thoughts?.length === 0 && <div className="text-ink-faint">暂无</div>}
                  {data.thoughts?.map((t: any, i: number) => (
                    <div key={i}>
                      <span className="text-ink-faint text-xs">{String(t.at || "").slice(5, 16)}</span>{" "}
                      <span className="text-verm">{t.symbol ?? ""}</span> {t.reason ?? t.detail ?? JSON.stringify(t).slice(0, 80)}
                    </div>
                  ))}
                </div>
              </details>
            </div>
              <div className={card}>
              <strong className="text-[13px]">我的关注股</strong>
              <div className="flex gap-1 mt-2">
                <input value={watchSym} onChange={(e) => setWatchSym(e.target.value)}
                  placeholder="如 600176 / 515880"
                  className="flex-1 rounded border border-line bg-transparent px-2 py-1 text-[12px]" />
                <button onClick={addWatch} className="rounded bg-line px-2 text-[12px] shrink-0">加</button>
              </div>
              <div className="mt-2 space-y-1 max-h-40 overflow-y-auto text-[12px]">
                {data.watch?.length === 0 && <div className="text-ink-faint">还没关注任何标的</div>}
                {data.watch?.map((w: any) => (
                  <div key={w.symbol} className="flex justify-between">
                    <span>{w.symbol}</span>
                    <button onClick={() => assistantApi.liveRemoveWatch(w.symbol).then(load)}
                      className="text-ink-faint hover:text-verm">×</button>
                  </div>
                ))}
              </div>
            </div>
              <div className={card}>
              <strong className="text-[13px]">发现（快讯·热榜·社交）</strong>
              <div className="mt-2 space-y-1 max-h-52 overflow-y-auto pr-1 text-[12px]">
                {data.discovery?.length === 0 && <div className="text-ink-faint">暂无线索</div>}
                {data.discovery?.map((d: any) => (
                  <div key={d.discovery_id} className="min-w-0">
                    {d.local_ts && <span className="text-ink-faint text-xs">{d.local_ts}</span>}{" "}
                    <span className="text-ink-faint text-xs">
                      {d.adapter_id === "l2_flash" ? "快讯" : d.adapter_id === "dailyhot" ? "热榜" : "社交"}
                    </span>{" "}
                    {d.canonical_url ? (
                      <a href={d.canonical_url} target="_blank" rel="noreferrer" className="truncate hover:text-gold">
                        {d.title}
                      </a>
                    ) : (
                      <span className="truncate">{d.title}</span>
                    )}
                  </div>
                ))}
              </div>
            </div>
            </aside>
              <div className="space-y-6 min-w-0">
              {/* v237 盯仓面板：持仓日研（v202 落库）——持有者视角每日快扫，主栏置顶 */}
            {(data.position_reviews?.length ?? 0) > 0 && (
              <section className={card}>
                <div className="flex items-baseline justify-between gap-2 flex-wrap">
                  <strong>今晨盯仓 · {data.position_reviews[0]?.day}</strong>
                  <span className="text-[11px] text-ink-faint">每日 8:30 快扫 · 持仓不提高事实评分</span>
                </div>
                <div className="mt-2 space-y-3">
                  {data.position_reviews.map((r: any) => (
                    <article key={r.symbol + ":" + r.account_type}
                      className={"border-l-4 pl-3 " + (r.watch_level === "high" ? "border-verm" : r.watch_level === "watch" ? "border-gold" : "border-line")}>
                      <div className="flex items-baseline gap-2 flex-wrap">
                        <span className="stat-num text-[15px] font-bold">{r.symbol}</span>
                        <span className="text-xs text-ink-faint">{r.account_type === "real" ? "真实" : "模拟"} · {r.quantity} 股</span>
                        {r.watch_level === "high" ? <span className="display-serif inline-block rotate-[-2deg] bg-verm px-1.5 py-0.5 text-[10px] tracking-widest text-paper shadow-[1px_1px_0_rgba(42,37,30,0.3)]">警</span> : null}
                        {r.watch_level === "watch" ? <span className="display-serif bg-gold-warm px-1.5 py-0.5 text-[10px] tracking-widest text-paper">盯</span> : null}
                      </div>
                      {r.facts_delta && r.facts_delta !== "无" ? <div className="mt-1 text-sm"><span className="text-ink-faint">事实变化｜</span>{r.facts_delta}</div> : null}
                      {r.still_holding_reason ? <div className="mt-0.5 text-sm"><span className="text-ink-faint">持有理由｜</span>{r.still_holding_reason}</div> : null}
                      {r.counter_evidence ? <div className="mt-0.5 text-sm text-verm"><span className="text-ink-faint">反证｜</span>{r.counter_evidence}</div> : null}
                      {r.exit_review ? <div className="mt-0.5 text-sm"><span className="text-ink-faint">退出复核｜</span>{r.exit_review}</div> : null}
                      {(r.flat_view || r.position_view) ? (
                        <div className="mt-1 grid grid-cols-1 md:grid-cols-2 gap-x-4 gap-y-1 text-[12px] leading-relaxed text-ink-soft">
                          {r.flat_view ? <div><span className="text-ink-faint">空仓视角｜</span>{r.flat_view}</div> : null}
                          {r.position_view ? <div><span className="text-ink-faint">持仓视角｜</span>{r.position_view}</div> : null}
                        </div>
                      ) : null}
                    </article>
                  ))}
                </div>
              </section>
            )}

            <div className={card}>
              <strong>重要事件及证据</strong>
              <div className="mt-1 space-y-2.5">
                {(data.cards || []).length === 0 && <div className="text-[12px] text-ink-faint">暂无解读卡</div>}
                {(data.cards || []).slice(0, 8).map((c: any) => (
                  <div key={c.card_id} className="text-[12px] min-w-0">
                    <div className="flex items-baseline gap-2"><span className="stat-num text-[11px] text-ink-faint shrink-0">{String(c.created_at).slice(6)}</span>
                    <span className={"font-serif text-[15px] font-bold leading-snug " + (c.wake_status !== "archive" ? "text-verm-deep" : "text-ink")}>{c.theme}</span></div>
                    <div className="text-sm leading-relaxed text-ink-soft">{c.what}</div>
                    {c.why ? <div className="text-[11px] text-gold">影响：{c.why}</div> : null}
                  </div>
                ))}
              </div>
            </div>
              <div className={card}>
              <strong>现在需要注意什么</strong>
              <div className="mt-1 space-y-1 text-[12px]">
                <div>持仓 {fmt(paper?.positions?.length)} 只 / 候选 {fmt(data.candidates?.length)} 只 / 解读卡 {fmt(data.pipeline?.stages?.cards)} 张</div>
                <div>今日 LLM ¥{u.today?.cost ?? 0}（{fmt(u.today?.calls)} 次，含小卡解析）</div>
                <div>非心跳唤醒 {fmt(data.pipeline?.stages?.wake)} 次 / 简报 {fmt(data.briefings?.length)} 条</div>
                {data.briefings?.[0] && <div>最新：{String(data.briefings[0].created_at).slice(6)} {data.briefings[0].title}</div>}
              </div>
            </div>
              <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
                <div className={card}>
              <strong className="text-[13px]">收集文件（官方公告）</strong>
              <div className="mt-2 space-y-1 max-h-52 overflow-y-auto pr-1 text-[12px]">
                {data.files?.length === 0 && <div className="text-ink-faint">暂无</div>}
                {data.files?.map((f: any) => (
                  <div key={f.doc_id} className="flex gap-2 min-w-0">
                    <span className="text-ink-faint shrink-0">{String(f.fetched_at || "").slice(5, 10)}</span>
                    {f.source_url ? (
                      <a href={f.source_url} target="_blank" rel="noreferrer" onClick={() => markSeen(f.doc_id)}
                        title={f.title + "（点击在新标签打开原文）"}
                        className={`truncate underline decoration-dotted underline-offset-2 ${
                          seen.has(f.doc_id) ? "text-ink-faint" : "text-ink hover:text-gold"}`}>
                        {f.title}
                      </a>
                    ) : (
                      <button onClick={() => markSeen(f.doc_id)} title={f.title}
                        className={`truncate text-left underline decoration-dotted underline-offset-2 ${
                          seen.has(f.doc_id) ? "text-ink-faint" : "text-ink hover:text-gold"}`}>
                        {f.title}
                      </button>
                    )}
                  </div>
                ))}
              </div>
              <div className="text-xs text-ink-faint mt-2">灰色=已读</div>
            </div>
                <div className={card}>
              <strong className="text-[13px]">复盘包 / 简报</strong>
              <div className="mt-2 space-y-1 max-h-52 overflow-y-auto pr-1 text-[12px]">
                {/* v68：简报渲染——此前后端已下发 data.briefings 但本面板只渲染
                    data.reviews（EOD 复盘包），盘中简报从未上屏（2026-12-07 实案） */}
                {data.briefings?.length > 0 && (
                  <div className="space-y-1 mb-2">
                    {data.briefings.slice(0, 6).map((b: any) => (
                      <div key={b.notif_id} className="min-w-0">
                        <div className="text-xs text-ink-faint">
                          {String(b.created_at || "").slice(11, 16)} · 简报 · {b.status}
                        </div>
                        <div className="truncate">{b.title}</div>
                        <div className="text-[13px] text-gold whitespace-pre-wrap">{b.body}</div>
                      </div>
                    ))}
                  </div>
                )}
                {data.reviews?.length === 0 && <div className="text-ink-faint">暂无（EOD 后生成）</div>}
                {data.reviews?.map((r: any) => (
                  <div key={r.review_id} className="flex justify-between items-center gap-2">
                    <span className="truncate">{r.plan_date} 复盘</span>
                    <a href={`/api/assistant/live/review-export?plan_date=${r.plan_date}`} download
                      className="shrink-0 rounded border border-line px-1.5 text-[13px] hover:bg-wash">下载</a>
                  </div>
                ))}
              </div>
              {board.premarket?.[0] && (
                <div className="text-xs text-ink-faint pt-2 mt-2 border-t border-line">
                  盘前 {board.premarket[0].plan_date}: {board.premarket[0].plan_note || "—"}
                </div>
              )}
            </div>
              </div>
              {/* 朱批栏：批注带朱砂压边 */}
              <div className="relative">
                <span className="display-serif absolute -top-2.5 left-3 z-10 rotate-[-2deg] bg-verm px-1.5 py-0.5 text-[10px] tracking-widest text-paper shadow-[1px_1px_0_rgba(42,37,30,0.3)]">朱批</span>
                <div className={card}>
              <strong>决策便利贴</strong>
              {board.theses?.length === 0 && <div className="text-[12px] text-ink-faint mt-2">暂无活跃决策</div>}
              <div className="max-h-44 overflow-y-auto mt-2 space-y-2">
                {board.theses?.map((t: any) => (
                  <div key={t.thesis_id} className="rounded-lg bg-card border border-line p-2.5 text-[12px]">
                    <div className="flex justify-between"><strong>{t.symbol}</strong>
                      <span className="text-ink-faint text-xs">{t.playbook_id}</span></div>
                    <div className="mt-0.5">{t.thesis_statement}</div>
                    <div className="text-verm mt-1 text-[13px]">
                      失效 {JSON.parse(t.invalidation_json || "[]")[0]?.below ?? "—"} · 至 {String(t.valid_until || "").slice(5, 16)}
                    </div>
                  </div>
                ))}
              </div>
              <div className="flex gap-1 pt-3">
                <input value={note} onChange={(e) => setNote(e.target.value)}
                  placeholder="写张便签" className="flex-1 rounded border border-line bg-transparent px-2 py-1.5 text-[12px]" />
                <button onClick={addNote} className="rounded bg-line px-3 text-[12px] shrink-0">贴上</button>
              </div>
              <div className="max-h-20 overflow-y-auto mt-2 space-y-1">
                {board.pinned_notes?.map((n: any) => (
                  <div key={n.note_id} className="rounded-lg bg-wash px-2 py-1.5 text-[12px] flex justify-between gap-2">
                    <span>📌 {n.content}</span>
                    <button onClick={() => assistantApi.liveUnpin(n.note_id).then(load)} className="text-ink-faint hover:text-verm shrink-0">×</button>
                  </div>
                ))}
              </div>
            </div>
              </div>
            </div>
          </div>

        </>
      )}

      {tab === "portfolio" && (
        <div className="space-y-4">
          <div className="flex items-center gap-2">
            <div className="flex gap-1.5">
              {ACCOUNTS.map((a) => (
                <button key={a.id} onClick={() => { setAccount(a.id); setChartSym(""); setChart(null); }}
                  className={`px-3 py-1 rounded-lg text-[12px] ${account === a.id ? "bg-ink text-card font-bold" : "bg-wash text-ink-soft"}`}>
                  {a.label}
                </button>
              ))}
            </div>
           
          </div>

          <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
            <div className={`${card} xl:col-span-2`}>
              <div className="flex items-baseline justify-between">
                <strong>{isReal ? "我的收益" : "模拟盘盈亏"}
                  <span className="text-xs font-normal text-ink-faint ml-1">本金 ¥{fmt(initCash)}</span>
                  <span className="ml-2 space-x-1">{["1M","3M","6M","ALL"].map((r) => (
                    <button key={r} onClick={() => setNavRange(r as any)} className={`rounded px-1.5 py-0.5 text-[11px] ${navRange === r ? "bg-ink text-white" : "bg-wash"}`}>{r}</button>
                  ))}</span></strong>
                <span className={pnl === null ? "text-ink-faint text-xl font-bold" : pnl >= 0 ? "text-pine text-xl font-bold" : "text-verm text-xl font-bold"}>
                  {pnl === null ? "—" : `${pnl >= 0 ? "+" : ""}${pnl.toFixed(2)}%`}
                </span>
              </div>
              {(() => {
              const src = (isReal ? (realOv?.nav_curve || []) : paper.nav_curve) || [];
              const cut = { "1M": 22, "3M": 66, "6M": 132, "ALL": 100000 }[navRange] || 100000;
              const pts = src.length > cut ? src.slice(src.length - cut) : src;
              return <NavCurve points={pts} h={160} />;
            })()}
            </div>
            <div className={card}>
              {isReal && (
                <div className="flex items-center gap-1 mt-1 mb-1">
                  <input value={newPrincipal} onChange={(e) => setNewPrincipal(e.target.value)}
                    placeholder="本金金额" className="text-xs px-2 py-1 rounded border border-line-strong bg-white w-24" />
                  <button onClick={() => {
                    const v = newPrincipal.trim();
                    if (!v) return;
                    assistantApi.liveSetPrincipal?.(v).then(() => { setMsg("本金已更新"); setNewPrincipal(""); load(); }).catch((e) => setMsg(String(e)));
                  }} className="text-xs px-2 py-1 rounded bg-ink-soft text-white hover:bg-ink-soft">设本金</button>
                  <span className="text-xs text-ink-faint">现金 ¥{realCash !== null ? fmt(realCash) : "—"} · 市值 ¥{realMv !== null ? fmt(realMv) : "—"}</span>
                </div>
              )}
              <strong className="text-[13px]">持仓分布</strong>
              <div className="mt-3">
                {pieItems.length === 0
                  ? <div className="text-[12px] text-ink-faint py-6 text-center">空仓{isReal ? `（现金 ¥${fmt(realOv?.cash ?? 0)}）` : cashNote(paper)}</div>
                  : <Pie items={pieItems} />}
              </div>
              <div className="text-xs text-ink-faint mt-2">现金 ¥{fmt(isReal ? (realOv?.cash ?? 0) : paper.cash)} · 总盈亏 {isReal && realOv ? `${(((Number(realOv.total_asset) / Number(realOv.principal || 1)) - 1) * 100).toFixed(2)}%` : "—"}</div>
            </div>
          </div>

          <div className={`${card}`}>
            <strong className="text-[13px]">持仓明细 & K 线</strong>
            {viewPositions.length === 0
              ? <div className="text-[12px] text-ink-faint mt-2">暂无持仓{isReal ? "（上报成交后显示）" : ""}</div>
              : (
                <div className="mt-2">
                  <table className="w-full text-[12px]">
                    <thead><tr className="text-ink-faint text-left">
                      <th className="py-1">标的</th><th>数量</th><th>成本</th><th>浮盈</th><th>买入日</th><th>K线</th></tr></thead>
                    <tbody>{viewPositions.map((p: any, i: number) => (
                      <tr key={i} className="border-t border-line">
                        <td className="py-1">{p.name ? `${p.name}【${p.symbol.split(".")[0]}】` : p.symbol}</td><td>{fmt(p.quantity)}</td><td>{p.avg_cost ? Number(p.avg_cost).toFixed(3) : (p.cost_price ?? "—")}</td><td className={(Number(p.value ?? 0) - Number(p.cost ?? 0)) >= 0 ? "text-verm" : "text-pine"}>{p.value != null ? `${((Number(p.value) - Number(p.cost ?? 0)) >= 0 ? "+" : "")}${(Number(p.value ?? 0) - Number(p.cost ?? 0)).toFixed(2)}` : "—"}</td><td>{p.first_buy_date ?? p.acquired_date ?? "—"}</td>
                        <td><button onClick={() => setChartSym(p.symbol)}
                          className={`rounded px-2 py-0.5 text-[13px] ${chartSym === p.symbol ? "bg-ink text-white" : "bg-wash"}`}>看图</button></td>
                      </tr>))}
                    </tbody>
                  </table>
                </div>
              )}
            {chartSym && chart && (
              <div className="mt-4 pt-3 border-t border-line">
                <div className="text-[12px] text-ink-faint mb-1">{chart.symbol} · {account === "real" ? "真实" : "模拟"}成交标注</div>
                <SymbolChart data={chart} />
              </div>
            )}
            {chartSym && !chart && <div className="text-[12px] text-ink-faint mt-2">加载 {chartSym} K 线中…</div>}
          </div>

          {(() => {
          // v170：真实模式用 realOv.trades（confirmed 成交）；模拟模式用 paper.recent_fills
          const fills = isReal ? (realOv?.trades || []) : (paper.recent_fills || []);
          return fills.length > 0 ? (
            <div className={card}>
              <strong className="text-[13px]">成交记录（最近 {fills.length} 笔）</strong>
              <div className="max-h-52 overflow-y-auto mt-2">
                <table className="w-full text-[12px]">
                  <thead><tr className="text-ink-faint text-left"><th>日期</th><th>标的</th><th>方向</th><th>量</th><th>价</th></tr></thead>
                  <tbody>{fills.map((f: any, i: number) => (
                    <tr key={i} className="border-t border-line">
                      <td>{isReal ? (f.traded_date || "") : (f.source_ts || "").slice(5, 16)}</td><td>{f.name ? `${f.name}【${f.symbol.split(".")[0]}】` : f.symbol}</td>
                      <td className={f.side === "buy" ? "text-verm" : "text-pine"}>{f.side === "buy" ? "买" : "卖"}</td>
                      <td>{fmt(f.quantity)}</td><td>{isReal ? f.price : f.price}{!isReal && f.fee ? ` /费${f.fee}` : ""}</td>
                    </tr>))}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null;
        })()}
        </div>
      )}

      {tab === "picks" && (
        <div className={card}>
          <div className="flex items-baseline justify-between">
            <strong>它看好的</strong>
            <span className="text-[13px] text-ink-faint">每晚 15:10 全市场筛选（流动性/均线）+ LLM 深研；红=反对证据多，绿=支持多；展开行=论据原文与板块</span>
          </div>
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-[12px] min-w-[640px]">
              <thead><tr className="text-ink-faint text-left">
                <th className="py-1.5">日期</th><th>代码</th><th>等级</th><th>分档</th><th>动作</th></tr></thead>
              <tbody>
                {data.candidates?.length === 0 && (
                  <tr><td colSpan={5} className="py-6 text-center text-ink-faint">
                    暂无候选——明早全市场宇宙播种后，每晚 20:00 自动更新
                  </td></tr>)}
                {data.candidates?.map((c: any, i: number) => (
                  <Fragment key={i}>
                  <tr className="border-t border-line">
                    <td className="py-1.5">{c.night}</td>
                    <td className="font-medium">{c.symbol ?? "—"}<span className="text-ink-faint"> {c.name}</span>
                      {c.sector ? <span className="ml-1 rounded bg-wash px-1 text-[11px] text-gold">{c.sector}</span> : null}
                    </td>
                    <td>{c.grade ?? "—"}</td>
                    <td><span className={String(c.tier).startsWith("候选") ? "text-pine font-bold" : "text-gold"}>{c.tier}</span></td>
                    <td>
                      {c.support_n != null ? (
                        <span>支持{c.support_n}/反对{c.against_n}</span>
                      ) : "—"}
                      {c.action ? <div className="text-gold">{c.action}</div> : null}
                    </td>
                  </tr>
                  {/* v214 论据上屏（v215 Fragment 包裹修语法）：support/against 文本随 v212 API 字段展开 */}
                  {((c.support?.length || 0) + (c.against?.length || 0)) > 0 && (
                    <tr className="border-t border-dashed border-wash">
                      <td colSpan={5} className="py-1.5 pl-6 text-[12px] leading-5">
                        {c.support?.length ? (
                          <div className="text-pine">
                            <span className="font-medium">支持论据：</span>
                            {c.support.map((s: string, j: number) => <div key={j}>· {s}</div>)}
                          </div>
                        ) : null}
                        {c.against?.length ? (
                          <div className="mt-0.5 text-verm">
                            <span className="font-medium">反对/未知：</span>
                            {c.against.map((s: string, j: number) => <div key={j}>· {s}</div>)}
                          </div>
                        ) : null}
                      </td>
                    </tr>
                  )}
                  </Fragment>))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* ===== 问 Trader（查账，v84 USER_QUERY）===== */}
      {tab === "overview" && (
        <div className="mt-4 rounded-xl border border-line bg-card p-4">
          <strong className="text-base">问 Trader（查账）</strong>
          <div className="mt-2 flex gap-2">
            <input value={askQ} onChange={(e) => setAskQ(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") askTrader(); }}
              placeholder="例：为什么选 600176 进候选？/ 巨石今天的回购公告怎么看？"
              className="flex-1 rounded border border-line bg-transparent px-2 py-1.5 text-sm" />
            <button onClick={askTrader} disabled={askBusy || !askQ.trim()}
              className="rounded bg-ink-soft px-3 py-1.5 text-sm text-white disabled:opacity-40">
              {askBusy ? "查账中…" : "提问"}
            </button>
          </div>
          {askAns && <div className="mt-3 text-sm leading-6 whitespace-pre-wrap border-t border-wash pt-2">{askAns}</div>}
          {askEv.length > 0 && (
            <div className="mt-2 text-[12px] text-ink-faint space-y-0.5">
              <div>引用证据：</div>
              {askEv.slice(0, 5).map((e, i) => <div key={i}>E{i + 1}. {e}</div>)}
            </div>
          )}
        </div>
      )}

      {/* ===== 盘中/盘后交流（总览底部）===== */}
      {tab === "overview" && <ChatPanel />}

      {showReset && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30" onClick={() => setShowReset(false)}>
          <div className="rounded-xl bg-card p-5 w-[420px] shadow-xl text-sm" onClick={(e) => e.stopPropagation()}>
            <strong className="text-base">级联重置模拟仓</strong>
            <p className="text-[12px] text-ink-faint mt-2 leading-relaxed">
              旧账户封存（历史可查），活跃决策链全部收口，记忆/复盘/经验/便签保留。
            </p>
            <input value={resetReason} onChange={(e) => setResetReason(e.target.value)} placeholder="重置原因（必填，进审计）"
              className="w-full rounded border border-line bg-transparent px-2 py-1.5 text-[12px] mt-3" />
            <input value={resetCash} onChange={(e) => setResetCash(e.target.value)} placeholder="新本金（留空沿用；建议 5000 贴近实盘）"
              className="w-full rounded border border-line bg-transparent px-2 py-1.5 text-[12px] mt-2" />
            <div className="flex gap-2 mt-4 justify-end">
              <button onClick={() => setShowReset(false)} className="rounded border border-line px-3 py-1.5 text-[12px]">取消</button>
              <button onClick={doReset} className="rounded bg-verm text-white px-4 py-1.5 text-[12px]">确认重置</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function cashNote(paper: any) {
  return paper.cash ? `（现金 ¥${fmt(paper.cash)}）` : "";
}


/** 盘中/盘后交流（v42）：底部全宽对话面板，关联当时可见上下文。 */
const askTrader = async () => {
    setAskBusy(true);
    setAskAns("");
    try {
      const r = await assistantApi.traderAsk(askQ.trim());
      setAskAns(r.answer || (r as any).error || "（无回答）");
      setAskEv(r.evidence || []);
    } catch (e: any) {
      setAskAns("查账失败：" + String(e?.message || e));
    } finally {
      setAskBusy(false);
    }
  };

function ChatPanel() {
  const [msgs, setMsgs] = useState<any[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const boxRef = useRef<HTMLDivElement>(null);

  const load = () =>
    assistantApi.liveChat().then((d: any) => setMsgs(d.messages || [])).catch(() => {});
  useEffect(() => {
    load();
    const t = setInterval(load, 6000);
    return () => clearInterval(t);
  }, []);
  useEffect(() => {
    boxRef.current?.scrollTo({ top: boxRef.current.scrollHeight });
  }, [msgs]);

  const send = () => {
    if (!input.trim() || sending) return;
    setSending(true);
    assistantApi.liveChatSend({ message: input, conversation: "general" })
      .then(() => { setInput(""); load(); })
      .finally(() => setSending(false));
  };

  return (
    <div className="rounded-xl bg-card p-4 dark:bg-ink">
      <div className="flex items-baseline justify-between">
        <strong className="text-[13px]">盘中 / 盘后交流</strong>
        <span className="text-xs text-ink-faint">
          回答基于当时可见上下文（持仓/决策/简报），不预测、不出买卖指令
        </span>
      </div>
      <div ref={boxRef} className="mt-2 h-52 overflow-y-auto space-y-2 pr-1">
        {msgs.length === 0 && (
          <div className="text-[12px] text-ink-faint py-6 text-center">
            向系统提问或讨论当前盘面——例如"巨石今天的回购公告你怎么看？"
          </div>
        )}
        {msgs.map((m: any) => (
          <div key={m.msg_id} className="space-y-1">
            <div className="flex justify-end">
              <div className="rounded-lg bg-ink text-card px-3 py-1.5 text-[12px] max-w-[70%]">
                {m.user_message}
              </div>
            </div>
            <div className="flex justify-start">
              <div className={`rounded-lg px-3 py-1.5 text-[12px] max-w-[80%] leading-relaxed ${
                m.status === "error" ? "bg-verm-wash text-verm" : "bg-card border border-line"}`}>
                {m.response ?? <span className="text-ink-faint">思考中…</span>}
              </div>
            </div>
          </div>
        ))}
      </div>
      <div className="flex gap-2 mt-3">
        <input value={input} onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && send()}
          placeholder="问点什么…（Enter 发送）"
          className="flex-1 rounded-lg border border-line bg-transparent px-3 py-2 text-[13px]" />
        <button onClick={send} disabled={sending}
          className="rounded-lg bg-ink text-card px-4 py-2 text-[13px] disabled:opacity-50">
          {sending ? "…" : "发送"}
        </button>
      </div>
    </div>
  );
}
