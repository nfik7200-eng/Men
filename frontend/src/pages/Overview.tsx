import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { AlertPage, ChainStatus, DashboardSummary, Health, IntelStatus } from "../api/types";
import { BarChart, StackedBar, type Segment } from "../charts";
import { DataOriginBanner } from "../components/intel";
import { EmptyState, ErrorState, Figures, Loading, PageHeader, Panel, Pill, type Tone } from "../components/ui";
import { chainLabel } from "../lib/address";
import { deriveAttention } from "../lib/attention";
import { fmtInt, fmtTime, humanize } from "../lib/format";
import { useApi, type ApiState } from "../lib/useApi";

/** What useApi returns: the request state plus its retry. */
type Loaded<T> = ApiState<T> & { reload: () => void };

export function chainTone(c: ChainStatus) {
  if (c.connected) return "ok" as const;
  return c.configured ? ("warn" as const) : ("idle" as const);
}

export function chainStateLabel(c: ChainStatus): string {
  if (c.connected) return "Connected";
  if (c.adapter_implemented && c.usable_providers.length > 0) return "Adapter ready, not connected";
  if (c.adapter_implemented) return "No usable provider";
  return c.configured ? "Configured, no adapter" : "Not configured";
}

const sentence = (s: string): string => {
  const h = humanize(s);
  return h.charAt(0).toUpperCase() + h.slice(1);
};

const RUN_TONE: Record<string, Tone> = { completed: "ok", running: "info", queued: "idle", partial: "warn", failed: "bad" };

function AttentionList({ summary, health, alerts }: {
  summary: Loaded<DashboardSummary>;
  health: Loaded<Health>;
  alerts: Loaded<AlertPage>;
}) {
  // Wait for every input: an all-clear must never flash before health or alerts arrive.
  const settled = summary.status !== "loading" && health.status !== "loading" && alerts.status !== "loading";
  const items = settled
    ? deriveAttention({
        summary: summary.status === "ready" ? summary.data : null,
        health: health.status === "ready" ? health.data : null,
        unreadAlerts: alerts.status === "ready" ? alerts.data.unread : null,
      })
    : [];
  const allChecked = summary.status === "ready" && health.status === "ready" && alerts.status === "ready";
  const unchecked = settled
    ? [health.status === "error" ? "Health check unavailable" : null, alerts.status === "error" ? "Alert count unavailable" : null].filter(
        (n): n is string => n !== null,
      )
    : [];
  return (
    <section className="attention" aria-labelledby="attention-heading">
      <div className="attention-head">
        <h2 id="attention-heading">Needs attention</h2>
        {items.length > 0 ? <span className="attention-count">{fmtInt(items.length)}</span> : null}
      </div>
      {!settled ? <Loading label="Checking what needs attention…" /> : null}
      {settled && summary.status === "error" ? <ErrorState error={summary.error} onRetry={summary.reload} /> : null}
      {items.length > 0 ? (
        <ul className="attention-list">
          {items.map((item) => (
            <li key={item.id} className={`attention-row attention-${item.tone}`}>
              <span className="attention-text">{item.text}</span>
              <Link to={item.to} aria-label={`${item.action}: ${item.text}`}>
                {item.action}
              </Link>
            </li>
          ))}
        </ul>
      ) : null}
      {unchecked.length > 0 ? (
        <ul className="attention-unchecked">
          {unchecked.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      ) : null}
      {allChecked && items.length === 0 ? <p className="attention-clear">Nothing needs attention.</p> : null}
    </section>
  );
}

function ChainBand({ c }: { c: ChainStatus }) {
  const head = c.latest_observation
    ? (c.position_kind === "block" ? c.latest_observation.head_block : c.latest_observation.head_slot)
    : undefined;
  return (
    <Panel title={chainLabel(c.chain)} aside={<Pill tone={chainTone(c)}>{chainStateLabel(c)}</Pill>} className="band">
      <dl className="kv">
        <dt>Head {c.position_kind}</dt>
        <dd className="num">{head === undefined ? "Not retrieved" : head === null ? "—" : fmtInt(head)}</dd>
        <dt>Transactions stored</dt>
        <dd className="num">{fmtInt(c.transactions_stored)}</dd>
        <dt>Last retrieval</dt>
        <dd className="mono">{fmtTime(c.last_successful_retrieval)}</dd>
      </dl>
    </Panel>
  );
}

function SystemBand({ health }: { health: Loaded<Health> }) {
  return (
    <Panel title="System" className="band">
      {health.status === "loading" ? <Loading /> : null}
      {health.status === "error" ? <ErrorState error={health.error} onRetry={health.reload} /> : null}
      {health.status === "ready" ? (
        <dl className="kv">
          <dt>Database</dt>
          <dd>
            <Pill tone={health.data.database === "ok" ? "ok" : "bad"}>{sentence(health.data.database)}</Pill>
          </dd>
          <dt>Storage writes</dt>
          <dd>
            <Pill tone={health.data.storage_writes === "allowed" ? "ok" : "bad"}>{sentence(health.data.storage_writes)}</Pill>
          </dd>
          <dt>Version</dt>
          <dd className="mono">{health.data.version}</dd>
        </dl>
      ) : null}
    </Panel>
  );
}

function Verification({ intel }: { intel: Loaded<IntelStatus> }) {
  return (
    <Panel title="Verification">
      {intel.status === "loading" ? <Loading /> : null}
      {intel.status === "error" ? <ErrorState error={intel.error} onRetry={intel.reload} /> : null}
      {intel.status === "ready" ? (
        <>
          <DataOriginBanner origin={intel.data.data_origin} />
          <StackedBar
            label="Verification"
            unit="transactions"
            segments={[
              { key: "corroborated", label: "Corroborated", value: intel.data.verification.corroborated, tone: "ok" },
              { key: "unverified", label: "Unverified", value: intel.data.verification.unverified, tone: "idle" },
              { key: "conflicted", label: "Conflicted", value: intel.data.verification.conflicted, tone: "warn" },
              { key: "invalidated", label: "Invalidated", value: intel.data.verification.invalidated, tone: "bad" },
            ]}
          />
          <Figures
            label="Analysis"
            items={[
              { label: "Analysed wallets", value: intel.data.analysed_wallets, hint: `${fmtInt(intel.data.analysis_runs)} runs` },
              { label: "Anomalies in latest runs", value: intel.data.anomalies },
              { label: "Findings", value: intel.data.findings },
              { label: "Research leads", value: intel.data.opportunity_candidates },
            ]}
          />
        </>
      ) : null}
    </Panel>
  );
}

export default function Overview() {
  const health = useApi(api.health);
  const summary = useApi(api.summary);
  const intel = useApi(api.intelStatus);
  const alerts = useApi(() => api.alerts({ unread: true, limit: 1 }));

  return (
    <>
      <PageHeader
        title="Overview"
        actions={
          health.status === "ready" ? <span className="muted mono">Checked {fmtTime(health.data.timestamp)}</span> : undefined
        }
      />
      <AttentionList summary={summary} health={health} alerts={alerts} />

      <div className="grid grid-3 overview-bands">
        {summary.status === "ready" ? summary.data.chains.map((c) => <ChainBand key={c.chain} c={c} />) : null}
        <SystemBand health={health} />
      </div>

      {summary.status === "loading" ? <Loading label="Loading summary…" /> : null}
      {summary.status === "ready" ? <SummaryBody summary={summary.data} intel={intel} /> : <Verification intel={intel} />}
    </>
  );
}

function SummaryBody({ summary, intel }: { summary: DashboardSummary; intel: Loaded<IntelStatus> }) {
  const p = summary.providers;
  const providerSegments: Segment[] = [
    { key: "healthy", label: "Healthy", value: p.healthy, tone: "ok" },
    { key: "degraded", label: "Degraded", value: p.degraded, tone: "warn" },
    { key: "unavailable", label: "Unavailable", value: p.unavailable, tone: "bad" },
    { key: "untested", label: "Untested", value: p.untested, tone: "idle" },
    { key: "disabled", label: "Disabled", value: p.disabled, tone: "info" },
  ];
  const runBars: Segment[] = Object.entries(summary.ingestion.runs_by_status).map(([status, n]) => ({
    key: status,
    label: sentence(status),
    value: n,
    tone: RUN_TONE[status] ?? "idle",
  }));

  return (
    <>
      {summary.transactions_stored === 0 ? (
        <p className="notice">
          No blockchain data has been ingested yet. Open Wallet Intelligence, look up an address
          and choose "Retrieve recent activity" to fetch real data from a provider.
        </p>
      ) : null}
      <div className="grid overview-figures">
        <Panel title="Data held">
          <Figures
            label="Data held"
            items={[
              { label: "Wallets", value: summary.wallets_stored },
              { label: "Watchlisted addresses", value: summary.watchlisted_addresses },
              { label: "Transactions", value: summary.transactions_stored },
              { label: "Transfers", value: summary.transfers_stored },
              { label: "Open investigations", value: summary.open_investigations },
            ]}
          />
        </Panel>
        <div className="stack">
          <Verification intel={intel} />
          <div className="grid grid-2">
            <Panel title="Providers by state" aside={<span className="muted">{fmtInt(p.rpc_providers)} RPC providers</span>}>
              <StackedBar label="Providers by state" segments={providerSegments} />
            </Panel>
            <Panel title="Ingestion runs" aside={<span className="muted">{fmtInt(summary.ingestion.runs_total)} in total</span>}>
              <BarChart label="Ingestion runs" bars={runBars} />
            </Panel>
          </div>
        </div>
      </div>
      <div className="grid grid-2">
        <Panel title="Recent findings">
          {summary.recent_findings.length === 0 ? (
            <EmptyState title="No findings recorded">
              Findings appear here when they are attached to an investigation.
            </EmptyState>
          ) : (
            <ul className="list">
              {summary.recent_findings.map((f) => (
                <li key={f.finding_id} className="finding-row">
                  <span className="mono">{f.finding_id}</span>
                  <span>{sentence(f.finding_type)}</span>
                  <Pill tone="info">{sentence(f.status)}</Pill>
                </li>
              ))}
            </ul>
          )}
        </Panel>
        <Panel title="Recent activity">
          {summary.recent_activity.length === 0 ? (
            <EmptyState title="No activity yet">
              Create a <Link to="/watchlists">watchlist</Link> or an{" "}
              <Link to="/investigations">investigation</Link> to get started.
            </EmptyState>
          ) : (
            <ul className="list activity">
              {summary.recent_activity.map((a, i) => (
                <li key={`${a.created_at}-${i}`}>
                  <span className="mono muted">{fmtTime(a.created_at)}</span>
                  <span>{a.summary}</span>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>
    </>
  );
}
