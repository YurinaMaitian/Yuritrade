/** market_assistant API client（/api/assistant 命名空间）。 */
import { authHeaders } from "@/lib/apiAuth";

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api/assistant${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...authHeaders(), ...(init?.headers ?? {}) },
  });
  if (!response.ok) {
    const detail = await response.text().catch(() => "");
    throw new Error(`${response.status}: ${detail.slice(0, 200)}`);
  }
  return response.json() as Promise<T>;
}

export const assistantApi = {
  health: () => req<{ status: string; mode: string }>("/health"),
  safety: () => req<Record<string, unknown>>("/safety"),
  notifications: (limit = 50) => req<{ notifications: any[] }>(`/notifications?limit=${limit}`),
  signals: (status = "active") => req<{ signals: any[] }>(`/signals?status=${status}`),
  nav: () => req<{ history: any[] }>("/nav"),
  calendar: (tradeDate: string) => req<{ is_open: boolean | null }>(`/calendar?trade_date=${tradeDate}`),
  realTrades: (accountId: string) => req<{ trades: any[] }>(`/real-trades?account_id=${accountId}`),
  createRealTrade: (body: Record<string, unknown>) =>
    req<{ trade_id: string }>("/real-trades", { method: "POST", body: JSON.stringify(body) }),
  confirmRealTrade: (tradeId: string) =>
    req<{ status: string }>(`/real-trades/${encodeURIComponent(tradeId)}/confirm`, { method: "POST", body: "{}" }),
  relationsSnapshot: () => fetch("/api/assistant/relations/snapshot.md", { headers: authHeaders() })
    .then((r) => { if (!r.ok) throw new Error(String(r.status)); return r.text(); }),
  proposeRelation: (body: Record<string, unknown>) =>
    req<{ status: string }>("/relations", { method: "POST", body: JSON.stringify(body) }),
  reviewRelation: (body: Record<string, unknown>) =>
    req<{ status: string }>("/relations/review", { method: "POST", body: JSON.stringify(body) }),
  experiments: () => req<{ experiments: any[] }>("/experiments"),
  createExperiment: (body: Record<string, unknown>) =>
    req<{ run_id: string }>("/experiments", { method: "POST", body: JSON.stringify(body) }),
  timeline: (limit = 200) => req<{ events: any[] }>(`/timeline?limit=${limit}`),
  ops: () => req<{ heartbeats: any[]; audit_actions: Record<string, number>; db_bytes: number }>("/ops"),
  auditFunnel: (day: string, symbol: string, strategy: string) =>
    req<Record<string, any>>(`/audit/funnel?day=${day}&symbol=${encodeURIComponent(symbol)}&strategy_id=${encodeURIComponent(strategy)}`),
  auditWakes: (runId: string) =>
    req<{ wakes: any[] }>(`/audit/wakes?run_id=${encodeURIComponent(runId)}`),
  auditValidations: () => req<{ validations: any[] }>("/audit/validations"),
  auditTrader: () => req<{ decisions: any[] }>("/audit/trader-decisions"),
  liveAddWatch: (body: { symbol: string; note?: string }) =>
    req<{ ok: boolean }>("/live/watch", {
      method: "POST", body: JSON.stringify(body),
    }),
  liveRemoveWatch: (symbol: string) =>
    req<{ ok: boolean }>("/live/watch/remove", {
      method: "POST", body: JSON.stringify({ symbol }),
    }),
  liveChart: (symbol: string, account: string = "advisor_portfolio") =>
    req<any>(`/live/chart?symbol=${encodeURIComponent(symbol)}&account=${encodeURIComponent(account)}`),
  liveChat: (conversation: string = "general") =>
    req<{ messages: any[] }>(`/live/chat?conversation=${encodeURIComponent(conversation)}`),
  traderAsk: (question: string) =>
    req<{ answer: string; evidence: string[]; symbols: string[]; uncertainties?: string[] }>(
      "/live/trader-ask", { method: "POST", body: JSON.stringify({ question }) }),
  liveChatSend: (body: { message: string; conversation?: string; decision_id?: string }) =>
    req<{ msg_id: string; response: string; status: string }>("/live/chat", {
      method: "POST", body: JSON.stringify(body),
    }),
  liveDashboard: () =>
    req<any>("/live/dashboard"),
  liveReset: (body: { account: string; reason: string }) =>
    req<{ archived_account: string; chains_closed: number }>("/live/reset", {
      method: "POST", body: JSON.stringify(body),
    }),
  liveAddNote: (body: { content: string; pinned?: boolean; source?: string }) =>
    req<{ note_id: string }>("/live/notes", {
      method: "POST", body: JSON.stringify(body),
    }),
  liveRealOverview: () => req<any>("/real/overview"),
    liveRealNav: () => req<{ points: { day: string; nav: string }[] }>("/live/real-nav"),
  liveSetPrincipal: (principal: string) =>
    req<{ principal: string }>("/real/principal", {
      method: "POST", body: JSON.stringify({ principal }),
    }),
  liveCreateIssue: (body: { title: string; seed_card_id?: string; symbol?: string }) =>
    req<{ issue_id: string }>("/issues", {
      method: "POST", body: JSON.stringify(body),
    }),
  liveUnpin: (noteId: string) =>
    req<{ ok: boolean }>("/live/notes/unpin", {
      method: "POST", body: JSON.stringify({ note_id: noteId }),
    }),
  liveStatus: () =>
    req<{ date: string; events_today: number; docs_fetched_today: number;
          minute_bars_today: number; notification_outbox: Record<string, number>;
          last_heartbeat: string | null; live_paper_mode: string;
          real_trading: string;
          intel_flash: { title: string; source_published_at: string | null }[];
          active_topics: { topic_id: string; title: string; status: string;
                           priority: string }[];
          llm_usage: { calls_today: number; cost_today_cny: number;
                       by_purpose: Record<string, { calls: number; cost: number }> } }>(
        "/live/status"),
  experimentScorecard: (runId: string) =>
    req<{ run_id: string; status?: string; blocking_reason?: string;
          dimensions: Record<string, { status: string; blocking: boolean;
                                       evidence: Record<string, unknown> }> }>(
      `/experiments/${encodeURIComponent(runId)}/scorecard`),
  experimentDetail: (runId: string) => req<{ experiment: any }>(`/experiments/${encodeURIComponent(runId)}`),
  experimentAction: (runId: string, action: string) =>
    req<{ status: string }>(`/experiments/${encodeURIComponent(runId)}/${action}`,
      { method: "POST", body: "{}" }),
  experimentActivity: (runId: string, limit = 50) =>
    req<{ orders: any[]; signals: any[]; leaks: any[] }>(
      `/experiments/${encodeURIComponent(runId)}/activity?limit=${limit}`),
  experimentAnalysis: (runId: string) =>
    req<{ docs: any[]; llm_runs: number; llm_ok: number }>(
      `/experiments/${encodeURIComponent(runId)}/analysis`),
  klineSymbols: () => req<{ symbols: { symbol: string; hasMinute: boolean }[] }>("/klines/symbols"),
  klines: (symbol: string, source: string, day?: string, upto?: string) =>
    req<{ bars: any[] }>(`/klines?symbol=${encodeURIComponent(symbol)}&source=${source}` +
      (day ? `&day=${day}` : "") + (upto ? `&upto=${encodeURIComponent(upto)}` : "")),
};
