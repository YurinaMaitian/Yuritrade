import { useEffect, useState } from "react";
import { Link } from "react-router";
import { pageWrap, pageTitle, card, cardTitle, btn, btnActive, input, tableHead, muted, badge } from "@/components/assistant/theme";
import { assistantApi } from "@/lib/assistantApi";

const TAG_COLOR: Record<string, string> = {
  S: "bg-sky-200 dark:bg-sky-800", O: "bg-indigo-200 dark:bg-indigo-800",
  B: "bg-slate-200 dark:bg-slate-700", X: "bg-green-200 dark:bg-green-800",
  R: "bg-purple-200 dark:bg-purple-800", C: "bg-orange-200 dark:bg-orange-800",
  T: "bg-red-200 dark:bg-red-800",
};

export default function ReplayLabPage() {
  const [experiments, setExperiments] = useState<any[]>([]);
  const [events, setEvents] = useState<any[]>([]);
  const [msg, setMsg] = useState("");
  const [form, setForm] = useState({ replay_interval: "[2026-11-02,2026-12-01)", label: "", budget_cny: "20", llm_mode: "structured_extraction_only", simulation_mode: "historical_pit",
    symbols: "600176,000823,515880", pace: "0.2", analyze: true, playbook: "", trader: false, trader_interval: "0", preset: "", custom_events: "", initial_cash: "100000" });
  const [busy, setBusy] = useState(false);

  const act = (runId: string, action: string) => {
    assistantApi.experimentAction(runId, action).then(reload).catch((e) => setMsg(String(e)));
  };
  const reload = () => {
    assistantApi.experiments().then((r) => setExperiments(r.experiments)).catch((e) => setMsg(String(e)));
    assistantApi.timeline(200).then((r) => setEvents(r.events)).catch(() => {});
  };
  useEffect(reload, []);

  const create = async () => {
    if (busy) return;
    if (!/^\[\d{4}-\d{2}-\d{2},\d{4}-\d{2}-\d{2}\)$/.test(form.replay_interval)) {
      setMsg("区间格式必须是 [YYYY-MM-DD,YYYY-MM-DD)"); return;
    }
    setBusy(true); setMsg("创建中…");
    try {
      const body: any = { ...form };
      const s = form.replay_interval.slice(1, 11);
      const addD = (d: string, n: number) => {
        const [y, mo, da] = d.split("-").map(Number);
        const t = new Date(y, mo - 1, da + n);
        return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, "0")}-${String(t.getDate()).padStart(2, "0")}`;
      };
      if (form.simulation_mode === "synthetic_stress" && form.preset === "blackswan") {
        body.synthetic_events = [
          { kind: "rumor", symbol: "600176.SH", visible_at: `${s}T10:05:00+08:00`,
            payload: { title: "[合成传闻] 重大订单落地", content: "未经证实的市场传闻" } },
          { kind: "halt", symbol: "000823.SZ", visible_at: `${addD(s, 1)}T09:35:00+08:00`, payload: {} },
          { kind: "limit_down", symbol: "515880.SH", visible_at: `${addD(s, 3)}T13:30:00+08:00`, payload: {} },
        ];
      }
      if (form.simulation_mode === "synthetic_stress" && form.preset === "rumorstorm") {
        body.synthetic_events = [0, 1, 2].map((i) => ({
          kind: "rumor", symbol: "600176.SH",
          visible_at: `${addD(s, i)}T10:0${5 + i}:00+08:00`,
          payload: { title: `[合成传闻] 版本${i + 1}`, content: "连环传闻，检验重复唤醒抑制与方向冻结" } }));
      }
      if (form.custom_events.trim()) {
        try {
          const parsed = JSON.parse(form.custom_events);
          if (Array.isArray(parsed) && parsed.length) {
            body.synthetic_events = [...(body.synthetic_events ?? []), ...parsed];
          }
        } catch {
          setMsg("自定义事件 JSON 解析失败，已忽略（需为 [{kind,symbol,visible_at,payload}] 数组）");
          setBusy(false);
          return;
        }
      }
      const r = await assistantApi.createExperiment(body);
      setMsg(`已创建：${r.run_id}（虚拟时钟，双时间显示）`);
      reload();
    } catch (e) { setMsg(String(e)); } finally { setBusy(false); }
  };

  return (
    <div className={pageWrap}>
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h1 className={pageTitle}>回放实验室</h1>
        <span><span className="rounded-md bg-[#e7f0e7] px-2 py-0.5 text-xs text-[#3d7a4a]">R1 历史回放</span> <span className="rounded-md bg-[#fbe9d8] px-2 py-0.5 text-xs text-[#a05a20] dark:bg-[#3d2c1e] dark:text-[#eda45e]">
          historical_replay · 结果不得冒充前向
        </span></span>
      </header>
      <section className={card}>
        <h2 className={cardTitle}>创建回放实验</h2>
        <div className="flex flex-wrap items-end gap-2 text-sm">
          <label className="flex items-center gap-1">开始
            <input type="date" value={form.replay_interval.slice(1, 11)} disabled={busy}
              onChange={(e) => setForm({ ...form, replay_interval: `[${e.target.value},${form.replay_interval.slice(12)}` })}
              className={input} /></label>
          <label className="flex items-center gap-1">结束（不含）
            <input type="date" value={form.replay_interval.slice(12, 22)} disabled={busy}
              onChange={(e) => setForm({ ...form, replay_interval: `${form.replay_interval.slice(0, 12)}${e.target.value})` })}
              className={input} /></label>
          <label className="flex items-center gap-1">名称
            <input value={form.label} disabled={busy} onChange={(e) => setForm({ ...form, label: e.target.value })}
              className={input + " w-32"} /></label>
          <label className="flex items-center gap-1">LLM 预算(¥)
            <input type="number" value={form.budget_cny} disabled={busy} onChange={(e) => setForm({ ...form, budget_cny: e.target.value })}
              className={input + " w-20"} />
          <label className="flex items-center gap-1">本金(¥)
            <input type="number" step="10000" value={form.initial_cash} disabled={busy}
              onChange={(e) => setForm({ ...form, initial_cash: e.target.value })}
              className={input + " w-24"} /></label></label>
          <label className="flex items-center gap-1">模式
            <select value={form.simulation_mode} onChange={(e) => setForm({ ...form, simulation_mode: e.target.value })}
              className={input}>
              <option value="historical_pit">历史 PIT 回放</option>
              <option value="synthetic_stress">合成压力</option>
              <option value="forward_paper" disabled>实时前向（P7 开放）</option>
            </select></label>
          <label className="flex items-center gap-1">LLM 模式
            <select value={form.llm_mode} disabled={busy} onChange={(e) => setForm({ ...form, llm_mode: e.target.value })}
              className={input}>
              <option value="structured_extraction_only">结构化抽取（默认）</option>
              <option value="llm_decision">LLM 决策（训练污染风险）</option>
            </select></label>
          <label className="flex items-center gap-1">股票
            <input value={form.symbols} onChange={(e) => setForm({ ...form, symbols: e.target.value })}
              className={input + " w-64 font-mono"} /></label>
          <label className="flex items-center gap-1">速度(s)
            <input type="number" step="0.1" value={form.pace} onChange={(e) => setForm({ ...form, pace: e.target.value })}
              className={input + " w-16"} /></label>
          <label className="flex items-center gap-1">
            <input type="checkbox" checked={form.analyze} onChange={(e) => setForm({ ...form, analyze: e.target.checked })} />
            LLM 分析</label>
          <label className="flex items-center gap-1">策略
            <select value={form.playbook} onChange={(e) => setForm({ ...form, playbook: e.target.value })} className={input}>
              <option value="">无</option><option value="big_yang">大阳不破</option>
            </select></label>
          <label className="flex items-center gap-1">
            <input type="checkbox" checked={form.trader} onChange={(e) => setForm({ ...form, trader: e.target.checked })} />
            Trader 审议</label>
          {form.trader && (
            <label className="flex items-center gap-1">审议间隔(虚拟分钟,0=仅事件)
              <input type="number" min="0" step="1" value={form.trader_interval ?? "0"}
                onChange={(e) => setForm({ ...form, trader_interval: e.target.value })}
                className={input} style={{ width: "5.5rem" }} />
            </label>)}
          {form.simulation_mode === "synthetic_stress" && (
            <label className="flex items-center gap-1">剧本
              <select value={form.preset} onChange={(e) => setForm({ ...form, preset: e.target.value })} className={input}>
                <option value="">自定义/无</option>
                <option value="blackswan">黑天鹅（传闻+停牌+跌停）</option>
                <option value="rumorstorm">传闻风暴（三日连环）</option>
              </select></label>)}
          <button onClick={create} disabled={busy} className={btn + " disabled:opacity-50"}>
            {busy ? "创建中…" : "创建"}
          </button>
        </div>
        {msg && <p className="mt-2 text-sm">{msg}</p>}
                  {form.simulation_mode === "synthetic_stress" && (
            <textarea value={form.custom_events} onChange={(e) => setForm({ ...form, custom_events: e.target.value })}
              placeholder='自定义事件 JSON（可选，与剧本叠加）：[{"kind":"rumor","symbol":"600176.SH","visible_at":"2026-11-26T10:00:00+08:00","payload":{"title":"...","content":"..."}}]'
              className={input + " mt-2 h-16 w-full font-mono text-xs"} />)}
<p className={muted + " mt-1"}>批次内区间不得重叠（服务端 RPL-009 校验）；并发上限 2，其余排队。</p>
      </section>
      <section className={card}>
        <h2 className={cardTitle}>实验列表</h2>
        <table className="w-full text-xs">
          <thead><tr className="text-left text-muted-foreground">
            <th>名称</th><th>区间</th><th>模式</th><th>状态</th><th>LLM</th><th>worker</th><th>操作</th></tr></thead>
          <tbody>
            {experiments.map((e) => (
              <tr key={e.run_id} className="border-t border-[#f0e9dc] dark:border-[#332d24] text-[#4a3f30] dark:text-[#e2d7c3]">
                <td><Link className="underline" to={`/assistant/replay/${e.run_id}`}>{e.label}</Link>
                  <div className="font-mono text-[10px] text-muted-foreground">{e.run_id.slice(0, 8)}</div></td>
                <td className="font-mono">{e.replay_interval}</td>
                <td>{e.simulation_mode ?? e.mode}</td>
                <td>{e.status}</td>
                <td>{e.llm_mode === "llm_decision" ? "⚠️ 污染风险" : "结构化"}</td>
                <td>{e.worker_id ?? "—"}</td>
                <td>
                  {e.status === "created" && (
                    <button onClick={() => act(e.run_id, "start")}
                      className={btn + " px-2 py-0.5 text-xs"}>开始</button>)}
                  {e.status === "running" && (
                    <button onClick={() => act(e.run_id, "pause")}
                      className={btn + " mr-1 px-2 py-0.5 text-xs"}>暂停</button>)}
                  {e.status === "paused" && (
                    <button onClick={() => act(e.run_id, "resume")}
                      className={btn + " mr-1 px-2 py-0.5 text-xs"}>继续</button>)}
                  {(e.status === "created" || e.status === "running" || e.status === "paused") && (
                    <button onClick={() => act(e.run_id, "cancel")}
                      className={btn + " px-2 py-0.5 text-xs text-[#b0452e]"}>取消</button>)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {experiments.length === 0 && <p className="text-sm text-muted-foreground">暂无实验</p>}
      </section>
      <section className={card}>
        <h2 className={cardTitle}>统一时间轴（服务端截断）</h2>
        <p className={muted + " mb-2"}>
          S=Session O=Order B=Bar X=eXecution R=Review C=CompanyAction T=Time/Leak</p>
        <ul className="max-h-96 space-y-1 overflow-auto text-xs">
          {events.map((e, i) => (
            <li key={i} className="flex items-start gap-2 text-[#4a3f30] dark:text-[#e2d7c3]">
              <span className={`mt-0.5 rounded px-1 font-mono ${TAG_COLOR[e.tag] ?? ""}`}>{e.tag}</span>
              <span className="font-mono text-[#a2937c] dark:text-[#8d7f6a]">{e.at}</span>
              <span>{e.action}</span>
              <span className="break-all text-[#a2937c] dark:text-[#8d7f6a]">{e.detail?.slice(0, 120)}</span>
            </li>
          ))}
        </ul>
        {events.length === 0 && <p className="text-sm text-muted-foreground">暂无事件</p>}
      </section>
    </div>
  );
}
