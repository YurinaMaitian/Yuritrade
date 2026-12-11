// 精简版 apiAuth（v229 独立化）：只保留自有前端实际使用的 get/set/authHeaders。
// SSE ticket 逻辑随 Vibe 壳一并移除（LiveWorkbenchPage/assistantApi 均未使用，
// v229 迁移前已核实）。存储键名沿用 "vibe_trading_api_auth_key"——用户浏览器
// 里已有的钥匙不因壳更换而失效。
import { safeGet, safeRemove, safeSet } from "@/lib/storage";

const STORAGE_KEY = "vibe_trading_api_auth_key";

export function getApiAuthKey(): string {
  return safeGet(STORAGE_KEY) ?? "";
}

export function setApiAuthKey(key: string): void {
  safeSet(STORAGE_KEY, key);
}

export function clearApiAuthKey(): void {
  safeRemove(STORAGE_KEY);
}

export function authHeaders(): Record<string, string> {
  const key = getApiAuthKey();
  return key ? { Authorization: `Bearer ${key}` } : {};
}
