/** 五维可信度成绩单面板（§13.5）：不合并总分，阻断维度不得用收益抵消。 */
import { useEffect, useState } from "react";
import { assistantApi } from "@/lib/assistantApi";

const DIM_LABEL: Record<string, string> = {
  time_integrity: "时间可信度",
  environment_realism: "环境真实性",
  strategy_robustness: "策略稳健性",
  agent_credibility: "Agent 可信度",
  forward_consistency: "前向一致性",
};

export default function ScorecardPanel({ runId }: { runId: string }) {
  const [data, setData] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    assistantApi
      .experimentScorecard(runId)
      .then((d) => alive && setData(d))
      .catch((e) => alive && setErr(String(e)));
    return () => {
      alive = false;
    };
  }, [runId]);

  if (err) return <p className="text-xs text-[#b0452e]">成绩单加载失败: {err}</p>;
  if (!data) return <p className="text-xs text-[#a2937c]">成绩单加载中…</p>;

  const dims = Object.entries(data.dimensions ?? {}) as [string, any][];
  const badge = (s: string) =>
    s === "PASS" ? ["PASS", "text-[#2e7d4f]"]
    : s === "FAIL" ? ["FAIL", "text-[#b0452e]"]
    : ["not_tested", "text-[#a2937c]"];

  return (
    <div className="space-y-3">
      <h2 className="text-sm font-semibold">
        五维可信度成绩单
        <span className="ml-2 text-xs font-normal text-[#a2937c]">
          不合并总分；阻断维度失败不得用收益抵消
        </span>
      </h2>
      {data.blocking_reason && (
        <p className="text-xs text-[#b0452e]">阻断失败：{data.blocking_reason}</p>
      )}
      {dims.length === 0 && (
        <p className="text-xs text-[#a2937c]">尚无成绩单数据（实验进行中或未计算）</p>
      )}
      <div className="grid grid-cols-1 gap-2 md:grid-cols-2 xl:grid-cols-3">
        {dims.map(([name, d]) => {
          const [label, color] = badge(d.status);
          return (
            <div key={name} className="rounded-lg bg-[#faf6ef] p-2.5 text-xs dark:bg-[#2a251e]">
              <div className="flex items-center justify-between">
                <strong>{DIM_LABEL[name] ?? name}</strong>
                <span className={`font-bold ${color}`}>{label}</span>
              </div>
              {d.blocking && (
                <span className="mt-0.5 inline-block rounded bg-[#f5ecd9] px-1 text-[#8a6a1f]">
                  ⚠ 阻断维度
                </span>
              )}
              {d.evidence && Object.keys(d.evidence).length > 0 && (
                <pre className="mt-1.5 overflow-x-auto whitespace-pre-wrap text-[10px] text-[#6b5844] dark:text-[#b8a88d]">
                  {JSON.stringify(d.evidence, null, 2)}
                </pre>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
