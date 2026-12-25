import { RoleHint } from "../auth/RoleHint";
import { useCan } from "../auth/useAuth";
import { useState } from "react";
import { ApiError, api } from "../api/client";
import type { HealthCheck, Lifecycle, Provider } from "../api/types";
import { StackedBar, type Segment } from "../charts";
import { DataTable, type Column } from "../components/DataTable";
import { ErrorState, Loading, PageHeader, Panel, Pill, type Tone } from "../components/ui";
import { chainLabel } from "../lib/address";
import { fmtTime, humanize } from "../lib/format";
import { useApi } from "../lib/useApi";
import { ProvidersVisual } from "../viz/ProvidersVisual";
import { ProviderIntelligence } from "./ProviderIntel";

export const lifecycleTone: Record<Lifecycle, Tone> = {
  healthy: "ok",
  degraded: "warn",
  unavailable: "bad",
  untested: "info",
  adapter_available: "idle",
  configured: "idle",
  registered: "idle",
  disabled: "idle",
};

export const lifecycleLabel: Record<Lifecycle, string> = {
  healthy: "Healthy",
  degraded: "Degraded",
  unavailable: "Unavailable",
  untested: "Untested",
  adapter_available: "Adapter, not configured",
  configured: "Configured, no adapter",
  registered: "Registered only",
  disabled: "Disabled",
};

function ProviderActions({ p, onChange }: { p: Provider; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const [check, setCheck] = useState<HealthCheck | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const can = useCan("POST", `/providers/${p.id}/health-check`);
  const checkable = p.adapter_available && p.enabled && ["untested", "healthy", "degraded", "unavailable"].includes(p.lifecycle);

  const runCheck = async () => {
    setBusy(true);
    setError(null);
    try {
      setCheck(await api.healthCheck(p.id));
      onChange();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Health check failed.");
    } finally {
      setBusy(false);
    }
  };
  const toggle = async () => {
    setError(null);
    try {
      await api.setProviderEnabled(p.id, !p.enabled);
      onChange();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not change the provider.");
    }
  };

  return (
    <>
      <div className="row">
        {checkable ? (
          <button type="button" className="btn btn-small" disabled={busy || !can.allowed} title={can.reason} onClick={() => void runCheck()}>
            {busy ? "Checking…" : "Health check"}
          </button>
        ) : null}
        <button type="button" className="btn btn-small" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
          {open ? "Hide" : "Details"}
        </button>
      </div>
      {open || check || error ? (
        <div className="detail-row">
          {error ? <p className="field-error" role="alert">{error}</p> : null}
          {check ? (
            <p role="status">
              <Pill tone={check.ok ? "ok" : "bad"}>{check.ok ? "Check passed" : "Check failed"}</Pill>{" "}
              {check.outcome} · {check.latency_ms ?? "—"} ms
              {check.head_block !== null ? ` · block ${check.head_block}` : ""}
              {check.head_slot !== null ? ` · slot ${check.head_slot}` : ""}
              {check.detail ? <span className="muted"> · {check.detail}</span> : null}
            </p>
          ) : null}
          {open ? (
            <div className="stack">
              <dl className="kv">
                <dt>Operator</dt>
                <dd>{p.operator}</dd>
                <dt>Adapter</dt>
                <dd>{p.adapter_available ? "Available" : "None"}</dd>
                <dt>Access</dt>
                <dd>{p.access === "public" ? "Public (no key)" : "Requires credentials"}</dd>
                <dt>Configuration</dt>
                <dd>{p.configuration_note}</dd>
                <dt>Methods</dt>
                <dd className="mono">{p.methods.length ? p.methods.join(", ") : "None (no adapter)"}</dd>
                <dt>Rate limit</dt>
                <dd>{p.rate_limit}</dd>
                <dt>BIP throttle</dt>
                <dd>{p.client_rps !== null ? `${p.client_rps} requests/s (BIP policy, not a provider limit)` : "—"}</dd>
                <dt>Last outcome</dt>
                <dd>{p.last_outcome ?? "never contacted"}</dd>
              </dl>
              <ul className="list">
                {p.limitations.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
              {p.notes ? <p className="note">{p.notes}</p> : null}
              <div className="row">
                <a href={p.docs_url} target="_blank" rel="noopener noreferrer">Documentation</a>
                <a href={p.terms_url} target="_blank" rel="noopener noreferrer">Terms</a>
                <button type="button" className="btn btn-small" onClick={() => void toggle()} disabled={!can.allowed} title={can.reason}>
                  {p.enabled ? "Disable" : "Enable"}
                </button>
                <RoleHint can={can} />
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </>
  );
}

const registryColumns = (onChange: () => void): Column<Provider>[] => [
  {
    key: "provider",
    header: "Provider",
    priority: 1,
    sortValue: (p) => p.id,
    render: (p) => (
      <>
        <strong>{p.name}</strong>
        <div className="mono muted">{p.id}</div>
      </>
    ),
  },
  { key: "chain", header: "Chain", priority: 2, render: (p) => (p.chains.length ? p.chains.map(chainLabel).join(", ") : "—") },
  {
    key: "status",
    header: "Status",
    priority: 2,
    sortValue: (p) => p.lifecycle,
    render: (p) => <Pill tone={lifecycleTone[p.lifecycle]}>{lifecycleLabel[p.lifecycle]}</Pill>,
  },
  {
    key: "configuration",
    header: "Configuration",
    priority: 3,
    render: (p) => (
      <>
        {humanize(p.configuration_status)}
        {p.endpoint_host ? <div className="mono muted">{p.endpoint_host}</div> : null}
      </>
    ),
  },
  {
    key: "last-success",
    header: "Last success",
    priority: 2,
    sortValue: (p) => p.last_success_at,
    render: (p) => (
      <span className="mono">
        {fmtTime(p.last_success_at)}
        {p.last_latency_ms !== null ? <div className="muted">{p.last_latency_ms} ms</div> : null}
      </span>
    ),
  },
  { key: "actions", header: "Actions", priority: 2, render: (p) => <ProviderActions p={p} onChange={onChange} /> },
];

const STATE_ORDER: { key: string; tone: Tone }[] = [
  { key: "healthy", tone: "ok" },
  { key: "degraded", tone: "warn" },
  { key: "unavailable", tone: "bad" },
  { key: "untested", tone: "idle" },
  { key: "disabled", tone: "info" },
];

/** One segment per lifecycle present; the five headline states always show, any other state gets its own idle segment. */
export function providerStateSegments(providers: Provider[]): Segment[] {
  const counts = new Map<string, number>();
  for (const p of providers) counts.set(p.lifecycle, (counts.get(p.lifecycle) ?? 0) + 1);
  const known = new Set(STATE_ORDER.map((s) => s.key));
  const labelOf = (key: string) => (key in lifecycleLabel ? lifecycleLabel[key as Lifecycle] : humanize(key));
  const headline = STATE_ORDER.map(({ key, tone }) => ({ key, label: labelOf(key), value: counts.get(key) ?? 0, tone }));
  const rest = [...counts.entries()]
    .filter(([key]) => !known.has(key))
    .map(([key, value]) => ({ key, label: labelOf(key), value, tone: "idle" as Tone }));
  return [...headline, ...rest];
}

export default function Providers() {
  const providers = useApi(api.providers);
  return (
    <>
      <PageHeader
        title="Providers"
        lede="Registered data sources, what each one advertises, and what BIP has actually observed. Documented limits, tested capabilities and untested ones are shown separately."
      />
      <ProviderIntelligence />
      <h2 className="section-title">Registry and health checks</h2>
      {providers.status === "loading" ? <Loading /> : null}
      {providers.status === "error" ? <ErrorState error={providers.error} onRetry={providers.reload} /> : null}
      {providers.status === "ready" ? (
        <>
          <ProvidersVisual providers={providers.data} />
          <Panel title="Providers by state">
            <StackedBar label="Providers by state" segments={providerStateSegments(providers.data)} />
          </Panel>
          <DataTable
            caption="Provider registry"
            rows={providers.data}
            columns={registryColumns(providers.reload)}
            rowKey={(p) => p.id}
            empty="No providers registered."
            initialSort={{ key: "provider", dir: "asc" }}
          />
        </>
      ) : null}
      <p className="note">
        Health checks send two read-only requests (network identity, then the current block or
        slot) to that provider only. Credentialed endpoints are configured on the server with
        BIP_PROVIDER_* variables; their URLs and keys are never shown here.
      </p>
    </>
  );
}
