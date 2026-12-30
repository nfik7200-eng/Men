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
import { ChainIcon, EmptyArt, Icon, StatusGlyph } from "../viz/icons";
import { ProportionBar } from "../viz/charts";
import { ClusterGraph } from "../viz/ClusterGraph";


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
    <Panel title={chainLabel(c.chain)} aside={<Pill tone={chainTone(c)}>{chainStateLabel(c)}</Pill>} className={"band chain-card chain-card-" + chainTone(c)}>
      <div className="chain-card-head">
        <ChainIcon chain={c.chain} size={28} />
        <StatusGlyph tone={chainTone(c)} label={chainStateLabel(c)} />
        <span className="muted chain-card-state">{c.network}</span>
      </div>
      <div className="chain-metrics">
        <div className="chain-metric">
          <span className="chain-metric-value">{head === undefined ? "Not retrieved" : head === null ? "—" : fmtInt(head)}</span>
          <span className="chain-metric-label">Head {c.position_kind}</span>
        </div>
        <div className="chain-metric">
          <span className="chain-metric-value">{fmtInt(c.transactions_stored)}</span>
          <span className="chain-metric-label">Transactions stored</span>
        </div>
      </div>
      <dl className="kv chain-kv">
        <dt>Last retrieval</dt>
        <dd className="mono">{fmtTime(c.last_successful_retrieval)}</dd>
      </dl>
    </Panel>
  );
}

function SystemBand({ health }: { health: Loaded<Health> }) {
  return (
    <Panel className="band">
      {health.status === "loading" ? <Loading /> : null}
      {health.status === "error" ? <ErrorState error={health.error} onRetry={health.reload} /> : null}
      {health.status === "ready" ? (
        <>
        <div className="chain-card-head">
          <span className="sys-icon"><Icon name="system" size={20} /></span>
          <h2>System</h2>
        </div>
        <ul className="status-tiles">
          <li className="status-tile">
            <StatusGlyph tone={health.data.database === "ok" ? "ok" : "bad"} label={"Database " + sentence(health.data.database)} />
            <span className="status-tile-label">Database</span>
            <Pill tone={health.data.database === "ok" ? "ok" : "bad"}>{sentence(health.data.database)}</Pill>
          </li>
          <li className="status-tile">
            <StatusGlyph tone={health.data.storage_writes === "allowed" ? "ok" : "bad"} label={"Storage writes " + sentence(health.data.storage_writes)} />
            <span className="status-tile-label">Storage writes</span>
            <Pill tone={health.data.storage_writes === "allowed" ? "ok" : "bad"}>{sentence(health.data.storage_writes)}</Pill>
          </li>
          <li className="status-tile">
            <span className="glyph glyph-idle" aria-hidden="true"><Icon name="label" size={16} /></span>
            <span className="status-tile-label">Version</span>
            <span className="mono">{health.data.version}</span>
          </li>
        </ul>
        </>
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


/** Compact cluster graph preview on the Overview; the full interactive graph lives on the Clusters page. */
function ClusterPreview() {
  const eth = useApi(() => api.clusters("ethereum", "probable"));
  const sol = useApi(() => api.clusters("solana", "probable"));
  const ready = [eth, sol].filter((s) => s.status === "ready") as (Loaded<import("../api/types").ClustersOverview> & { data: import("../api/types").ClustersOverview })[];
  const total = ready.reduce((n, s) => n + s.data.clusters_total, 0);
  return (
    <Panel title="Cluster graph" aside={<Link to="/clusters" className="panel-link">Open clusters</Link>}>
      {eth.status === "loading" || sol.status === "loading" ? <Loading label="Loading clusters…" /> : null}
      
      <div className="cluster-preview-grid">
        {([["ethereum", eth], ["solana", sol]] as const).map(([chain, st]) => (
          <div className="cluster-preview" key={chain}>
            <div className="cluster-preview-head">
              <ChainIcon chain={chain} size={20} />
              <span>{chainLabel(chain)}</span>
              {st.status === "ready" ? <span className="muted">{fmtInt(st.data.clusters_total)} cluster(s)</span> : null}
            </div>
            {st.status === "error" ? <p className="muted" role="status">Cluster data unavailable.</p> : null}
            {st.status === "ready" ? (
              st.data.clusters.length === 0 ? (
                <div className="illustrated-empty illustrated-empty-small"><EmptyArt kind="clusters" /><span className="muted">No clusters yet</span></div>
              ) : (
                <ClusterGraph data={st.data} chain={chain} selected={null} onSelect={() => undefined} compact />
              )
            ) : null}
          </div>
        ))}
      </div>
      {ready.length === 2 && total === 0 ? null : (
        <p className="note">Preview only. Open Clusters to zoom, pan and inspect a cluster. Clusters are statistical signals or hypotheses, never an identity.</p>
      )}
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
          <dl className="kpi-grid" aria-label="Data held">
            {[
              { label: "Wallets", value: summary.wallets_stored, icon: "wallets", tone: "accent" },
              { label: "Watchlisted addresses", value: summary.watchlisted_addresses, icon: "watchlists", tone: "warn" },
              { label: "Transactions", value: summary.transactions_stored, icon: "transactions", tone: "info" },
              { label: "Transfers", value: summary.transfers_stored, icon: "transfers", tone: "violet" },
              { label: "Open investigations", value: summary.open_investigations, icon: "investigations", tone: "ok" },
            ].map((k) => (
              <div className="kpi" key={k.label}>
                <span className={"kpi-icon viz-fg-" + k.tone}><Icon name={k.icon} size={18} /></span>
                <dd className="kpi-value">{fmtInt(k.value)}</dd>
                <dt className="kpi-label">{k.label}</dt>
              </div>
            ))}
          </dl>
          <ProportionBar
            label="Stored records"
            segments={[
              { key: "tx", label: "Transactions", value: summary.transactions_stored, tone: "info" },
              { key: "tr", label: "Transfers", value: summary.transfers_stored, tone: "violet" },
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
      <ClusterPreview />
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
