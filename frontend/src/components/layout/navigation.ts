import { FlaskConical, Building2, Activity, BarChart3, BookOpen, Bot, CalendarClock, CandlestickChart, FileText, Layers, Settings, WalletCards } from "lucide-react";

export const NAVIGATION_GROUPS = [
  { id: "research", items: [
    { id: "agent", to: "/", icon: Bot },
    { id: "reports", to: "/reports", icon: FileText },
    { id: "researchArtifacts", to: "/research-artifacts", icon: BookOpen },
    { id: "paperTrading", to: "/paper-trading", icon: FlaskConical },
    { id: "portfolio", to: "/portfolio", icon: WalletCards },
  ] },
  { id: "analysis", items: [
    { id: "alphaZoo", to: "/alpha-zoo", icon: Layers },
    { id: "researchLab", to: "/research-lab", icon: FlaskConical },
    { id: "optionsLab", to: "/options", icon: CandlestickChart },
    { id: "correlation", to: "/correlation", icon: BarChart3 },
  ] },
  { id: "marketAssistant", items: [
    { id: "simLab", to: "/assistant", icon: FlaskConical },
    { id: "replayLab", to: "/assistant/replay", icon: Activity },
    { id: "liveWorkbench", to: "/assistant/live", icon: Activity },
    { id: "auditPage", to: "/assistant/audit", icon: BarChart3 },
  ] },
  { id: "automation", items: [
    { id: "pixelOffice", to: "/pixel-office", icon: Building2 },
    { id: "scheduled", to: "/scheduled", icon: CalendarClock },
    { id: "runtime", to: "/runtime", icon: Activity },
    { id: "settings", to: "/settings", icon: Settings },
  ] },
] as const;

export type NavigationItem = typeof NAVIGATION_GROUPS[number]["items"][number];

export function isNavigationActive(to: string, pathname: string): boolean {
  if (to === "/") return pathname === "/" || pathname === "/agent";
  // 非嵌套入口（如 /assistant 与 /assistant/replay 并列时）只允许精确匹配，
  // 否则父入口会对所有子路径保持高亮。
  if (to === "/assistant") return pathname === "/assistant";
  return pathname === to || pathname.startsWith(`${to}/`);
}
