import { useEffect, useState } from "react";
import { assistantApi } from "@/lib/assistantApi";

/** 实时工作台仪表盘（§13.2）：今日事件/采集/outbox/心跳。轮询 5s。 */
export default function LiveWorkbenchPage() {
  const [data, setData] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const tick = () =>
      assistantApi.liveStatus().then((d) => alive && setData(d)).catch((e) => alive && setErr(String(e)));
    tick();
    const t = setInterval(tick, 5000);
    return () => { alive = false; clearInterval(t); };
  }, []);

  if (err) return <p className="text-xs text-[#b0452e]">实时状态加载失败: {err}</p>;
  if (!data) return <p className="text-xs text-[#a2937c]">实时工作台连接中…</p>;

  const ob = data.notification_outbox || {};
  const stat = (k: string) => ob[k] ?? 0;
  const stale = !data.last_heartbeat;

  return (
    <div className="space-y-3 p-4">
      <h2 className="text-sm font-semibold">
        实时工作台
        <span className="ml-2 rounded bg-[#f5ecd9] px-1 text-[10px] text-[#8a6a1f]">
          {data.live_paper_mode}
        </span>
        <span className="ml-1 rounded bg-[#fde8e8] px-1 text-[10px] text-[#b0452e]">
          真实自动交易已禁用
        </span>
        {stale && (
          <span className="ml-1 rounded bg-[#fde8e8] px-1 text-[10px] text-[#b0452e]">
            ⚠ 无心跳（worker 可能停止）
          </span>
        )}
      </h2>
      <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
        {[
          ["今日事件", data.events_today],
          ["今日采集文档", data.docs_fetched_today],
          ["今日分钟 bar", data.minute_bars_today],
          ["最后心跳", data.last_heartbeat ?? "—"],
        ].map(([label, v]) => (
          <div key={label as string} className="rounded-lg bg-[#faf6ef] p-2.5 text-xs dark:bg-[#2a251e]">
            <div className="text-[#a2937c]">{label}</div>
            <div className="text-base font-bold">{String(v)}</div>
          </div>
        ))}
      </div>
      <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
        <div className="rounded-lg bg-[#faf6ef] p-2.5 text-xs dark:bg-[#2a251e]">
          <strong>LLM 用量（今日）</strong>
          <div className="mt-1">调用 {data.llm_usage?.calls_today ?? 0} 次 · 成本 ¥{data.llm_usage?.cost_today_cny ?? 0}</div>
          {Object.entries(data.llm_usage?.by_purpose ?? {}).map(([p, v]: any) => (
            <div key={p} className="text-[#a2937c]">{p}: {v.calls} 次 / ¥{v.cost}</div>
          ))}
        </div>
        <div className="rounded-lg bg-[#faf6ef] p-2.5 text-xs dark:bg-[#2a251e]">
          <strong>QQ outbox</strong>
          <span className="ml-2">待发送 {stat("pending")}</span>
          <span className="ml-2 text-[#2e7d4f]">已发送 {stat("sent")}</span>
          <span className="ml-2 text-[#b0452e]">失败 {stat("failed")}</span>
        </div>
      </div>
      {(data.active_topics?.length > 0) && (
        <div className="rounded-lg bg-[#faf6ef] p-2.5 text-xs dark:bg-[#2a251e]">
          <strong>活跃议题</strong>
          {data.active_topics.map((t: any) => (
            <div key={t.topic_id} className="mt-0.5">
              <span className={t.priority === "p1" ? "text-[#b0452e] font-bold" : ""}>
                [{t.priority === "p1" ? "P1" : "P2"}]
              </span>{" "}
              {t.title}
              <span className="ml-1 text-[#a2937c]">{t.status}</span>
            </div>
          ))}
        </div>
      )}
      {(data.intel_flash?.length > 0) && (
        <div className="rounded-lg bg-[#faf6ef] p-2.5 text-xs dark:bg-[#2a251e]">
          <strong>重要情报（L2 快讯最新）</strong>
          {data.intel_flash.map((it: any, i: number) => (
            <div key={i} className="mt-0.5">
              <span className="text-[#a2937c]">{it.source_published_at ?? ""}</span>{" "}
              {it.title}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
