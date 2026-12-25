import type { DashboardSummary, Health } from "../api/types";
import { chainLabel } from "./address";
import { fmtInt } from "./format";

export type AttentionItem = {
  id: string;
  tone: "bad" | "warn" | "info";
  text: string;
  to: string;
  action: string;
};

type Tone = AttentionItem["tone"];

const TONE_RANK: Record<Tone, number> = { bad: 0, warn: 1, info: 2 };

const plural = (n: number, noun: string): string => `${fmtInt(n)} ${noun}${n === 1 ? "" : "s"}`;

/**
 * Ranked "Needs attention" list. Rules whose input was not retrieved (null)
 * are skipped, so missing data never reads as a problem or as all-clear.
 * Sorted bad, warn, info; rule order is kept inside each tone.
 */
export function deriveAttention(input: {
  summary: DashboardSummary | null;
  health: Health | null;
  unreadAlerts: number | null;
}): AttentionItem[] {
  const { summary, health, unreadAlerts } = input;
  const items: AttentionItem[] = [];
  const add = (id: string, tone: Tone, text: string, to: string, action: string) =>
    items.push({ id, tone, text, to, action });

  if (health !== null) {
    if (health.database !== "ok") add("db", "bad", "Database unavailable", "/system", "System");
    if (health.storage_writes === "refused") {
      add("writes", "bad", "Storage writes refused", "/system", "System");
    }
  }
  if (summary !== null) addSummaryRules(summary, add);
  if (unreadAlerts !== null && unreadAlerts > 0) {
    add("alerts", "info", plural(unreadAlerts, "unread alert"), "/alerts", "Alerts");
  }

  // Array.prototype.sort is stable, so rule order survives within a tone.
  return items.sort((a, b) => TONE_RANK[a.tone] - TONE_RANK[b.tone]);
}

function addSummaryRules(
  summary: DashboardSummary,
  add: (id: string, tone: Tone, text: string, to: string, action: string) => void,
): void {
  const { providers, ingestion } = summary;
  if (providers.rpc_providers > 0 && providers.healthy === 0) {
    add("no-rpc", "bad", "No healthy RPC provider", "/providers", "Providers");
  }
  if (providers.unavailable > 0) {
    add("unavailable", "bad", `${plural(providers.unavailable, "provider")} unavailable`, "/providers", "Providers");
  }
  if (providers.degraded > 0) {
    add("degraded", "warn", `${plural(providers.degraded, "provider")} degraded`, "/providers", "Providers");
  }
  for (const c of summary.chains) {
    if (c.configured && !c.connected) {
      add(`chain-${c.chain}`, "warn", `${chainLabel(c.chain)}: configured, not connected`, "/chains", "Chains");
    }
  }
  const byStatus = ingestion.runs_by_status;
  const badRuns = (byStatus["partial"] ?? 0) + (byStatus["failed"] ?? 0);
  if (badRuns > 0) {
    add("runs", "warn", `${plural(badRuns, "ingestion run")} ended partial or failed`, "/system", "System");
  }
}
