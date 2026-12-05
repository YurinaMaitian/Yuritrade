import { useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { assistantApi } from "@/lib/assistantApi";
import { pageWrap, pageTitle, card, cardTitle, btn, btnActive, input, tableHead, muted, badge } from "@/components/assistant/theme";

export default function AuditPage() {
  const [sp, setSp] = useSearchParams();
  const tab = sp.get("tab") ?? "funnel";
  const [day, setDay] = useState("2026-12-04");
  const [symbol, setSymbol] = useState("600176.SH");
  const [strategy, setStrategy] = useState("big_yang_hold_v1");
  const [funnel, setFunnel] = useState<any>(null);
  const [validations, setValidations] = useState<any[]>([]);
  const [trader, setTrader] = useState<any[]>([]);
  const [runId, setRunId] = useState("");
  const [wakes, setWakes] = useState<any[]>([]);

  useEffect(() => { assistantApi.auditValidations().then((r) => setValidations(r.validations)).catch(() => {}); }, []);
  useEffect(() => { assistantApi.auditTrader().then((r) => setTrader(r.decisions)).catch(() => {}); }, []);
  useEffect(() => {
    if (tab === "funnel") assistantApi.auditFunnel(day, symbol, strategy).then(setFunnel).catch(() => setFunnel(null));
    if (tab === "wakes" && runId) assistantApi.auditWakes(runId).then((r) => setWakes(r.wakes)).catch(() => {});
  }, [tab, day, symbol, strategy, runId]);

  const TABS = [["funnel", "策略漏斗"], ["wakes", "行情唤醒"], ["validations", "数据源验证"], ["trader", "Trader 审计"]];
  return (
    <div className={pageWrap}>
      <h1 className={pageTitle}>策略 Playbook 与 Agent 审计</h1>
      <nav className="flex flex-wrap gap-1 border-b pb-2">
        {TABS.map(([k, label]) => (
          <button key={k} onClick={() => setSp({ tab: k })}
            className={tab === k ? btnActive : btn}>
            {label}</button>
        ))}
      </nav>

      {tab === "funnel" && (
        <section className="space-y-2">
          <div className="flex flex-wrap gap-2 text-sm">
            <input type="date" value={day} onChange={(e) => setDay(e.target.value)} className={input} />
            <input value={symbol} onChange={(e) => setSymbol(e.target.value)} className="w-28 rounded border bg-transparent px-2 py-1 font-mono" />
            <select value={strategy} onChange={(e) => setStrategy(e.target.value)} className={input}>
              <option value="big_yang_hold_v1">big_yang_hold_v1</option>
              <option value="event_direction">event_direction</option>
              <option value="technical_baseline_v1">technical_baseline_v1</option>
            </select>
          </div>
          {funnel ? (
            <div className={card + " text-sm"}>
              <p>管线：feature_ready {funnel.feature_ready ?? 0} → setup {funnel.setup ?? 0} →
                trigger {funnel.trigger ?? 0} → entry_plan {funnel.entry_plan ?? 0} →
                order {funnel.order ?? 0} → fill {funnel.fill ?? 0}；未成交 {funnel.no_fill ?? 0}</p>
              {Object.keys(funnel.no_fill_reasons ?? {}).length > 0 && (
                <ul className="mt-1 text-xs text-muted-foreground">
                  {Object.entries(funnel.no_fill_reasons).map(([k, v]) => <li key={k}>{k}: {String(v)}</li>)}
                </ul>
              )}
            </div>
          ) : <p className="text-sm text-muted-foreground">当日无记录（或未跑 --playbook）</p>}
        </section>
      )}

      {tab === "wakes" && (
        <section className="space-y-2 text-sm">
          <input value={runId} onChange={(e) => setRunId(e.target.value)} placeholder="run_id" className="w-72 rounded border bg-transparent px-2 py-1 font-mono" />
          <ul className="space-y-1">
            {wakes.map((w) => (
              <li key={w.wake_id}><span className="mr-2 rounded bg-slate-200 px-1 text-xs dark:bg-slate-700">{w.wake_reason}</span>
                <b>{w.symbol}</b> @ {w.bar_ts?.slice(5, 16)}</li>
            ))}
          </ul>
          {wakes.length === 0 && <p className="text-muted-foreground">无唤醒记录</p>}
        </section>
      )}

      {tab === "validations" && (
        <table className="w-full text-xs">
          <thead><tr className={tableHead}>
            <th>源</th><th>权限</th><th>bars</th><th>时间约定</th><th>状态</th><th>差异</th></tr></thead>
          <tbody>
            {validations.map((v) => (
              <tr key={v.source_id + v.checked_at} className="border-t border-[#f0e9dc] dark:border-[#332d24] text-[#4a3f30] dark:text-[#e2d7c3]">
                <td className="font-mono">{v.source_id}</td><td>{v.permission_status}</td>
                <td>{v.actual_bar_count ?? "—"}/{v.expected_bar_count ?? "—"}</td>
                <td>{v.timestamp_convention}</td>
                <td>{v.status}</td><td className="max-w-64 truncate">{v.discrepancy_report || "—"}</td></tr>
            ))}
          </tbody>
        </table>
      )}

      {tab === "trader" && (
        <table className="w-full text-xs">
          <thead><tr className={tableHead}>
            <th>时间</th><th>模板</th><th>decision</th><th>渲染消息</th><th>哈希</th></tr></thead>
          <tbody>
            {trader.map((d) => (
              <tr key={d.snapshot_id} className="border-t border-[#f0e9dc] dark:border-[#332d24] text-[#4a3f30] dark:text-[#e2d7c3]">
                <td className="font-mono">{d.snapshot_id.slice(0, 8)}</td>
                <td>{d.template_version ?? "—"}</td><td>{d.decision ?? "—"}</td>
                <td>{d.has_rendered_message ? "✓" : "✗"}</td>
                <td className="font-mono">{d.content_hash?.slice(0, 10)}</td></tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
