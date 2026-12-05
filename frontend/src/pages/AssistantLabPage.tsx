import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { assistantApi } from "@/lib/assistantApi";
import { pageWrap, pageTitle, badge, card, cardTitle, btn, btnActive, input, tableHead, muted } from "@/components/assistant/theme";

const TABS = ["总览", "事件与信号", "模拟实验", "真实组合", "关系与规则", "运维"] as const;

export default function AssistantLabPage() {
  const [sp, setSp] = useSearchParams();
  const tab = (sp.get("tab") ?? "总览") as (typeof TABS)[number];
  const setTab = (t: string) => setSp({ tab: t });
  return (
    <div className={pageWrap}>
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h1 className={pageTitle}>市场辅助总控台</h1>
        <span className={warnBadge()}>真实自动交易已禁用 · research_only</span>
      </header>
      <nav className="flex flex-wrap gap-1.5 border-b border-[#e8e0d4] pb-3 dark:border-[#3a342a]">
        {TABS.map((t) => (
          <button key={t} onClick={() => setTab(t)} className={tab === t ? btnActive : btn}>{t}</button>
        ))}
      </nav>
      {tab === "总览" && <Overview />}
      {tab === "事件与信号" && <EventsSignals />}
      {tab === "模拟实验" && <PaperView />}
      {tab === "真实组合" && <RealPortfolio />}
      {tab === "关系与规则" && <Relations />}
      {tab === "运维" && <OpsPanel />}
    </div>
  );
}

function warnBadge() { return "rounded-md bg-[#fbe9d8] px-2 py-0.5 text-xs text-[#a05a20] dark:bg-[#3d2c1e] dark:text-[#eda45e]"; }

function useLoad<T>(fn: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string>("");
  const reload = useCallback(() => {
    setError("");
    fn().then(setData).catch((e) => setError(String(e)));
  }, deps); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(reload, [reload]);
  return { data, error, reload };
}

function Overview() {
  const { data: health } = useLoad(() => assistantApi.health());
  const { data: safety } = useLoad(() => assistantApi.safety());
  const { data: notifs } = useLoad(() => assistantApi.notifications(20));
  return (
    <section className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <div className={card}>
          <h2 className={cardTitle}>健康与安全</h2>
          <p className="text-sm text-[#5c4a33] dark:text-[#d8cbb8]">status: {health?.status ?? "…"} · mode: {health?.mode ?? "…"}</p>
          <p className="text-sm text-[#5c4a33] dark:text-[#d8cbb8]">live_order_entry: {String(safety?.live_order_entry ?? "…")}</p>
        </div>
        <div className={card}>
          <h2 className={cardTitle}>日历查询</h2>
          <CalendarProbe />
        </div>
      </div>
      <div className={card}>
        <h2 className={cardTitle}>最近通知（outbox）</h2>
        <ul className="space-y-1.5 text-sm">
          {(notifs?.notifications ?? []).length === 0 && <li className={muted}>暂无通知</li>}
          {(notifs?.notifications ?? []).map((n: any) => (
            <li key={n.notif_id} className="flex items-center gap-2">
              <span className={badge}>{n.priority}</span>
              <span className="text-[#4a3f30] dark:text-[#e2d7c3]">{n.title}</span>
              <span className={muted}>{n.status}</span>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

function CalendarProbe() {
  const [date, setDate] = useState("2026-12-07");
  const [result, setResult] = useState("");
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <input type="date" value={date} onChange={(e) => setDate(e.target.value)} className={input} />
      <button className={btn} onClick={() =>
        assistantApi.calendar(date).then((r) =>
          setResult(r.is_open === null ? "无记录（fail-closed）" : r.is_open ? "开市" : "休市"))
          .catch((e) => setResult(String(e)))}>
        查询
      </button>
      <span className="text-[#5c4a33] dark:text-[#d8cbb8]">{result}</span>
    </div>
  );
}

function EventsSignals() {
  const { data } = useLoad(() => assistantApi.signals());
  return (
    <div className={card}>
      <h2 className={cardTitle}>活跃信号（每条可溯源到证据，置信度未校准）</h2>
      <ul className="space-y-2 text-sm">
        {(data?.signals ?? []).length === 0 && <li className={muted}>暂无活跃信号</li>}
        {(data?.signals ?? []).map((s: any) => (
          <li key={s.signal_id} className="rounded-lg bg-[#faf6ef] p-3 dark:bg-[#2a251e]">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-xs text-[#8a6a1f]">{s.symbol}</span>
              <span className="text-[#4a3f30] dark:text-[#e2d7c3]">方向 {s.direction} · 置信 {s.confidence}</span>
            </div>
            <p className="mt-1 text-xs text-[#8d7f6a] dark:text-[#a2937c]">{s.reasoning}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}

function PaperView() {
  const { data } = useLoad(() => assistantApi.nav());
  return (
    <div className={card}>
      <h2 className={cardTitle}>模拟净值（NAV 快照）</h2>
      <table className="w-full text-sm">
        <thead><tr className={tableHead}><th>日期</th><th>NAV</th><th>现金</th><th>市值</th><th>完整</th></tr></thead>
        <tbody className="text-[#4a3f30] dark:text-[#e2d7c3]">
          {(data?.history ?? []).map((r: any) => (
            <tr key={r.at} className="border-t border-[#f0e9dc] dark:border-[#332d24]">
              <td>{r.at}</td><td className="font-mono">{r.nav}</td><td className="font-mono">{r.cash}</td>
              <td className="font-mono">{r.positions_value}</td>
              <td>{r.incomplete ? "⚠️ 不完整" : "✓"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {(data?.history ?? []).length === 0 && <p className={muted}>暂无快照</p>}
    </div>
  );
}

function RealPortfolio() {
  const [accountId, setAccountId] = useState("real-1");
  const { data, reload } = useLoad(() => assistantApi.realTrades(accountId), [accountId]);
  const [form, setForm] = useState({ symbol: "", side: "buy", quantity: "", price: "", fee: "0", traded_date: "" });
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (busy) return;
    if (!form.symbol || !form.quantity || !form.price || !form.traded_date) { setMsg("请填写完整字段"); return; }
    setBusy(true); setMsg("提交中…");
    try {
      const r = await assistantApi.createRealTrade({ account_id: accountId, ...form });
      setMsg(`已创建待确认：${r.trade_id}（请在列表中确认入账）`);
      reload();
    } catch (e) { setMsg(String(e)); } finally { setBusy(false); }
  };
  const confirm = async (id: string) => {
    try { await assistantApi.confirmRealTrade(id); setMsg("已确认"); reload(); }
    catch (e) { setMsg(String(e)); }
  };
  const field = (k: keyof typeof form, label: string, type = "text") => (
    <label className="flex items-center gap-1.5 text-sm text-[#5c4a33] dark:text-[#d8cbb8]">{label}
      <input type={type} value={form[k]} disabled={busy} onChange={(e) => setForm({ ...form, [k]: e.target.value })}
        className={input + " w-28"} />
    </label>
  );
  return (
    <section className="space-y-4">
      <div className={card}>
        <h2 className={cardTitle}>录入真实成交（两步确认：先创建，再确认）</h2>
        <div className="flex flex-wrap items-end gap-2.5">
          {field("symbol", "代码")}
          <label className="text-sm text-[#5c4a33] dark:text-[#d8cbb8]">方向
            <select value={form.side} disabled={busy} onChange={(e) => setForm({ ...form, side: e.target.value })} className={input + " ml-1"}>
              <option value="buy">买入</option><option value="sell">卖出</option>
            </select>
          </label>
          {field("quantity", "数量", "number")}
          {field("price", "价格", "number")}
          {field("fee", "费用", "number")}
          {field("traded_date", "成交日", "date")}
          <button onClick={submit} disabled={busy} className={btn + " disabled:opacity-50"}>
            {busy ? "提交中…" : "创建待确认"}
          </button>
        </div>
        {msg && <p className="mt-2 text-sm text-[#5c4a33] dark:text-[#d8cbb8]">{msg}</p>}
        <p className="mt-1 text-xs text-[#a2937c]">历史成交 append-only，不可修改/删除；卖出受 T+1 可卖数量约束。</p>
      </div>
      <div className={card}>
        <h2 className={cardTitle}>真实成交记录</h2>
        <ul className="space-y-1.5 text-sm">
          {(data?.trades ?? []).map((t: any) => (
            <li key={t.trade_id} className="flex flex-wrap items-center gap-2 text-[#4a3f30] dark:text-[#e2d7c3]">
              <span className="font-mono text-xs text-[#8a6a1f]">{t.symbol}</span>
              {t.side} {t.quantity} @ {t.price}
              <span className={muted}>{t.traded_date}</span>
              {t.confirmed_at
                ? <span className="text-xs text-[#2e7d4f]">已确认</span>
                : <button onClick={() => confirm(t.trade_id)} className={btn + " px-2 py-0.5 text-xs"}>确认入账</button>}
            </li>
          ))}
        </ul>
        {(data?.trades ?? []).length === 0 && <p className={muted}>暂无记录</p>}
      </div>
    </section>
  );
}

function Relations() {
  const { data: md, reload } = useLoad(() => assistantApi.relationsSnapshot());
  const [form, setForm] = useState({ event_id: "", linked_event_id: "", link_type: "supply_chain", weight: "0.5" });
  const [msg, setMsg] = useState("");
  const propose = async () => {
    if (!form.event_id || !form.linked_event_id) { setMsg("请填写事件 ID"); return; }
    try {
      const r = await assistantApi.proposeRelation(form);
      setMsg(r.status === "approved" ? "已批准（reviewer 直批）" : "已提交，等待人工评审");
      reload();
    } catch (e) { setMsg(String(e)); }
  };
  return (
    <section className="space-y-4">
      <div className={card}>
        <h2 className={cardTitle}>提议关系（默认待评审）</h2>
        <div className="flex flex-wrap items-end gap-2.5 text-sm">
          {(["event_id", "linked_event_id", "link_type", "weight"] as const).map((k) => (
            <label key={k} className="flex items-center gap-1 text-[#5c4a33] dark:text-[#d8cbb8]">{k}
              <input value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} className={input + " w-28"} /></label>
          ))}
          <button onClick={propose} className={btn}>提交</button>
        </div>
        {msg && <p className="mt-2 text-sm text-[#5c4a33] dark:text-[#d8cbb8]">{msg}</p>}
      </div>
      <div className={card}>
        <h2 className={cardTitle}>关系快照（只读）</h2>
        <pre className="max-h-96 overflow-auto whitespace-pre-wrap rounded-lg bg-[#faf6ef] p-3 text-xs text-[#5c4a33] dark:bg-[#2a251e] dark:text-[#d8cbb8]">{md ?? "加载中…"}</pre>
      </div>
    </section>
  );
}

function OpsPanel() {
  const { data } = useLoad(() => assistantApi.ops());
  return (
    <section className="space-y-4 text-sm">
      <div className={card}>
        <h2 className={cardTitle}>来源心跳</h2>
        <table className="w-full text-xs">
          <thead><tr className={tableHead}><th>来源</th><th>最后成功</th><th>最后新文档</th><th>错误</th></tr></thead>
          <tbody className="text-[#4a3f30] dark:text-[#e2d7c3]">
            {(data?.heartbeats ?? []).map((h: any) => (
              <tr key={h.source_id} className="border-t border-[#f0e9dc] dark:border-[#332d24]">
                <td className="font-mono">{h.source_id}</td><td>{h.last_success_at ?? "—"}</td>
                <td>{h.last_new_document_at ?? "—"}</td><td>{h.last_error ?? "—"}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className={card}>
        <h2 className={cardTitle}>审计动作计数</h2>
        <pre className="whitespace-pre-wrap rounded-lg bg-[#faf6ef] p-3 text-xs text-[#5c4a33] dark:bg-[#2a251e] dark:text-[#d8cbb8]">{JSON.stringify(data?.audit_actions ?? {}, null, 1)}</pre>
        <p className="mt-1 text-xs text-[#a2937c]">assistant.db: {((data?.db_bytes ?? 0) / 1024).toFixed(1)} KiB</p>
      </div>
    </section>
  );
}
