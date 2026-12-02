import { describe, expect, it } from "vitest";
import type { ChainStatus, DashboardSummary, Health } from "../api/types";
import { deriveAttention } from "./attention";

const p: DashboardSummary["providers"] = {
  total: 3,
  rpc_providers: 3,
  configured: 3,
  adapters_available: 3,
  healthy: 1,
  degraded: 0,
  unavailable: 0,
  untested: 0,
  disabled: 0,
};

function chain(id: string, over: Partial<ChainStatus> = {}): ChainStatus {
  return {
    chain: id,
    family: "evm",
    network: "mainnet",
    position_kind: "block",
    configured: true,
    adapter_implemented: true,
    connected: true,
    data_available: true,
    transactions_stored: 0,
    latest_stored_block: null,
    latest_stored_slot: null,
    last_successful_retrieval: null,
    latest_observation: null,
    usable_providers: [],
    status_note: "",
    ...over,
  };
}

function base(over: Partial<DashboardSummary> = {}): DashboardSummary {
  return {
    generated_at: "2026-12-01T00:00:00Z",
    chains: [chain("ethereum")],
    wallets_stored: 0,
    watchlisted_addresses: 0,
    transactions_stored: 0,
    transfers_stored: 0,
    watchlists: 0,
    open_investigations: 0,
    findings_stored: 0,
    recent_findings: [],
    recent_activity: [],
    providers: p,
    ingestion: { runs_total: 0, runs_by_status: {}, balance_changes_stored: 0, blocks_stored: 0 },
    ...over,
  };
}

const okHealth: Health = {
  status: "ok",
  version: "1",
  environment: "test",
  database: "ok",
  storage_writes: "allowed",
  timestamp: "2026-12-01T00:00:00Z",
};

const run = (
  summary: DashboardSummary | null,
  health: Health | null = okHealth,
  unreadAlerts: number | null = 0,
) => deriveAttention({ summary, health, unreadAlerts });
const ids = (items: ReturnType<typeof run>) => items.map((i) => i.id);

describe("deriveAttention", () => {
  it("is quiet when everything is fine", () => {
    expect(run(base())).toEqual([]);
  });

  it("skips rules whose input is null", () => {
    expect(deriveAttention({ summary: base(), health: null, unreadAlerts: null })).toEqual([]);
  });

  it("db: fires when the database is unavailable", () => {
    const out = run(base(), { ...okHealth, database: "unavailable" });
    expect(out).toEqual([
      { id: "db", tone: "bad", text: "Database unavailable", to: "/system", action: "System" },
    ]);
    expect(ids(run(base(), okHealth))).not.toContain("db");
  });

  it("writes: fires only when refused, not when unknown", () => {
    const out = run(base(), { ...okHealth, storage_writes: "refused" });
    expect(out).toEqual([
      { id: "writes", tone: "bad", text: "Storage writes refused", to: "/system", action: "System" },
    ]);
    expect(ids(run(base(), { ...okHealth, storage_writes: "unknown" }))).toEqual([]);
  });

  it("no-rpc: fires with RPC providers and none healthy; quiet at the boundaries", () => {
    const out = run(base({ providers: { ...p, healthy: 0 } }));
    expect(out).toEqual([
      { id: "no-rpc", tone: "bad", text: "No healthy RPC provider", to: "/providers", action: "Providers" },
    ]);
    expect(ids(run(base({ providers: { ...p, healthy: 1 } })))).toEqual([]);
    expect(ids(run(base({ providers: { ...p, rpc_providers: 0, healthy: 0 } })))).toEqual([]);
  });

  it("unavailable: fires above zero, plural unless one", () => {
    const [one] = run(base({ providers: { ...p, unavailable: 1 } }));
    expect(one).toEqual({
      id: "unavailable",
      tone: "bad",
      text: "1 provider unavailable",
      to: "/providers",
      action: "Providers",
    });
    expect(run(base({ providers: { ...p, unavailable: 2 } }))[0]?.text).toBe("2 providers unavailable");
    expect(ids(run(base({ providers: { ...p, unavailable: 0 } })))).toEqual([]);
  });

  it("degraded: fires above zero", () => {
    expect(run(base({ providers: { ...p, degraded: 1 } }))).toEqual([
      { id: "degraded", tone: "warn", text: "1 provider degraded", to: "/providers", action: "Providers" },
    ]);
    expect(run(base({ providers: { ...p, degraded: 4 } }))[0]?.text).toBe("4 providers degraded");
    expect(ids(run(base({ providers: { ...p, degraded: 0 } })))).toEqual([]);
  });

  it("chain: fires for configured but not connected, with the chain label", () => {
    const out = run(base({ chains: [chain("ethereum", { connected: false }), chain("solana")] }));
    expect(out).toHaveLength(1);
    expect(out[0]).toMatchObject({
      id: "chain-ethereum",
      tone: "warn",
      to: "/chains",
      action: "Chains",
    });
    expect(out[0]?.text).toMatch(/: configured, not connected$/);
    expect(out[0]?.text).not.toBe("ethereum: configured, not connected");
  });

  it("chain: quiet when not configured, or when connected", () => {
    expect(
      ids(run(base({ chains: [chain("ethereum", { configured: false, connected: false })] }))),
    ).toEqual([]);
    expect(ids(run(base({ chains: [chain("ethereum", { configured: true, connected: true })] })))).toEqual([]);
  });

  it("runs: counts partial plus failed, treating absent keys as zero", () => {
    const mk = (r: Record<string, number>) =>
      run(base({ ingestion: { runs_total: 9, runs_by_status: r, balance_changes_stored: 0, blocks_stored: 0 } }));
    expect(mk({ partial: 1 })).toEqual([
      {
        id: "runs",
        tone: "warn",
        text: "1 ingestion run ended partial or failed",
        to: "/system",
        action: "System",
      },
    ]);
    expect(mk({ partial: 1, failed: 2 })[0]?.text).toBe("3 ingestion runs ended partial or failed");
    expect(mk({ failed: 2 })[0]?.text).toBe("2 ingestion runs ended partial or failed");
    expect(ids(mk({ completed: 5, running: 1 }))).toEqual([]);
    expect(ids(mk({ partial: 0, failed: 0 }))).toEqual([]);
  });

  it("alerts: fires above zero only", () => {
    expect(run(base(), okHealth, 2)).toEqual([
      { id: "alerts", tone: "info", text: "2 unread alerts", to: "/alerts", action: "Alerts" },
    ]);
    expect(ids(run(base(), okHealth, 0))).toEqual([]);
  });

  it("formats large counts with fmtInt", () => {
    expect(run(base(), okHealth, 1234)[0]?.text).toBe("1,234 unread alerts");
  });

  it("orders bad before warn before info", () => {
    const out = run(base({ providers: { ...p, degraded: 1, unavailable: 2 } }), okHealth, 3);
    expect(out.map((i) => i.id)).toEqual(["unavailable", "degraded", "alerts"]);
    expect(out[0]?.text).toBe("2 providers unavailable");
    expect(out[2]?.text).toBe("3 unread alerts");
  });

  it("keeps rule order inside a tone", () => {
    const out = run(
      base({ providers: { ...p, healthy: 0, unavailable: 1 } }),
      { ...okHealth, database: "unavailable", storage_writes: "refused" },
    );
    expect(ids(out)).toEqual(["db", "writes", "no-rpc", "unavailable"]);
  });

  it("uses the singular for one", () => {
    expect(run(base(), okHealth, 1)[0]?.text).toBe("1 unread alert");
  });

  it("summary null: skips summary rules but still fires health and alert rules", () => {
    const out = run(null, { ...okHealth, database: "unavailable" }, 2);
    expect(out).toEqual([
      { id: "db", tone: "bad", text: "Database unavailable", to: "/system", action: "System" },
      { id: "alerts", tone: "info", text: "2 unread alerts", to: "/alerts", action: "Alerts" },
    ]);
  });

  it("summary null with nothing else: empty", () => {
    expect(run(null, okHealth, 0)).toEqual([]);
  });
});
