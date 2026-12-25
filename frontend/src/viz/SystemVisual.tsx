import type { LakeStatus, SystemHealth } from "../api/types";
import { Pill } from "../components/ui";
import { ChainIcon, Icon, StatusGlyph, type GlyphTone } from "./icons";
import { Distribution, Donut, DonutSplit, Gauge, MiniBar, StatTiles, StatusStrip, type VizTone } from "./summary";
import { chainLabel } from "../lib/address";
import { fmtBytes, fmtInt, fmtTime, humanize } from "../lib/format";

const STATUS_GLYPH: Record<SystemHealth["status"], GlyphTone> = { ok: "ok", degraded: "warn", critical: "bad" };
const RUN_GLYPH = (s: string): GlyphTone =>
  ["succeeded", "success", "ok"].includes(s) ? "ok" : ["partial"].includes(s) ? "warn" : ["failed", "error"].includes(s) ? "bad" : s === "running" ? "info" : "idle";

function HealthTile({ icon, label, tone, value, hint }: { icon: string; label: string; tone: GlyphTone; value: string; hint?: string | undefined }) {
  return (
    <div className={"v3-health tone-" + tone}>
      <span className="v3-health-icon"><Icon name={icon} size={20} /></span>
      <span className="v3-health-text">
        <span className="v3-health-label">{label}</span>
        <span className="v3-health-value">{value}</span>
        {hint ? <span className="v3-health-hint">{hint}</span> : null}
      </span>
      <StatusGlyph tone={tone} label={label + ": " + value} />
    </div>
  );
}

/** Visual health summary at the top of the System page. */
export function SystemVisual({ h }: { h: SystemHealth }) {
  const disk = h.disk;
  const p = h.providers;
  const runs = [...h.ingestion.recent_runs].reverse();
  const okRuns = h.ingestion.recent_runs.filter((r) => RUN_GLYPH(r.status) === "ok").length;
  const diskGlyph: GlyphTone = disk.writes === "allowed" ? "ok" : disk.writes === "refused" ? "bad" : "warn";
  const jobs = h.workers.jobs;
  const failing = jobs.filter((j) => j.consecutive_failures > 0).length;
  const workerGlyph: GlyphTone = !h.workers.enabled ? "idle" : h.workers.running ? (failing ? "warn" : "ok") : "warn";
  return (
    <section className="v3-section" aria-label="System health overview">
      <div className="v3-health-row" role="group" aria-label="Health indicators">
        <HealthTile icon="system" label="Server" tone={STATUS_GLYPH[h.status]} value={humanize(h.status)} hint={"up " + Math.round(h.uptime_seconds / 60) + " min"} />
        <HealthTile icon="database" label="Database" tone={h.database.status === "ok" ? "ok" : "bad"} value={humanize(h.database.status)} hint={fmtBytes(h.database.size_bytes) + " DB"} />
        <HealthTile icon="coverage" label="Disk writes" tone={diskGlyph} value={humanize(disk.writes)} hint={disk.free_ratio !== undefined ? (disk.free_ratio * 100).toFixed(0) + "% free" : undefined} />
        <HealthTile icon="providers" label="Providers" tone={p.unavailable > 0 || p.degraded > 0 ? "warn" : p.healthy > 0 ? "ok" : "idle"} value={p.healthy + " of " + p.total + " healthy"} />
        <HealthTile icon="settings" label="Scheduler" tone={workerGlyph} value={!h.workers.enabled ? "Disabled" : h.workers.running ? "Running" : "Stopped"} hint={failing ? failing + " job(s) failing" : undefined} />
        <HealthTile icon="shield" label="Backups" tone={h.backups.count > 0 ? "ok" : "warn"} value={h.backups.count > 0 ? fmtInt(h.backups.count) + " stored" : "None"} hint={h.backups.latest ? fmtTime(h.backups.latest.created_at) : undefined} />
      </div>
      <StatTiles
        label="System totals"
        items={[
          { icon: "signals", label: "Open signals", value: fmtInt(h.discovery.open_signals), tone: "accent" },
          { icon: "alerts", label: "Unread alerts", value: fmtInt(h.discovery.unread_alerts), tone: h.discovery.unread_alerts ? "warn" : "idle" },
          { icon: "transactions", label: "Failed runs 24h", value: fmtInt(h.ingestion.failed_runs_24h), tone: h.ingestion.failed_runs_24h ? "bad" : "ok" },
          { icon: "alerts", label: "Warnings", value: fmtInt(h.warnings.length), tone: h.warnings.length ? "warn" : "ok" },
        ]}
      />
      <div className="v3-summary-3">
        <div className="v3-block">
          <div className="v3-block-title"><span>Storage</span></div>
          <div className="gauge-row">
            {disk.free_ratio !== undefined ? <Gauge value={1 - disk.free_ratio} max={1} label="Disk used" /> : null}
            {disk.bip_used_bytes !== undefined && disk.max_data_bytes ? <Gauge value={disk.bip_used_bytes} max={disk.max_data_bytes} label="BIP quota" /> : null}
            <span className="v3-db-size">
              <Donut value={h.database.size_bytes} max={h.database.size_bytes + h.database.wal_bytes} label="Database share of database plus WAL" tone="info" center={fmtBytes(h.database.size_bytes) + " db"} />
              <span className="gauge-label">DB size</span>
            </span>
          </div>
          <p className="note muted v3-note">{disk.free_bytes !== undefined && disk.total_bytes !== undefined ? fmtBytes(disk.free_bytes) + " free of " + fmtBytes(disk.total_bytes) : "Disk space not measured."}{disk.bip_used_bytes !== undefined ? " · BIP uses " + fmtBytes(disk.bip_used_bytes) : ""}</p>
        </div>
        <div className="v3-block">
          <Distribution
            label="Providers by state"
            segments={[
              { key: "healthy", label: "Healthy", value: p.healthy, tone: "ok" as VizTone },
              { key: "degraded", label: "Degraded", value: p.degraded, tone: "warn" as VizTone },
              { key: "unavailable", label: "Unavailable", value: p.unavailable, tone: "bad" as VizTone },
              { key: "untested", label: "Untested", value: p.untested, tone: "idle" as VizTone },
              { key: "disabled", label: "Disabled", value: p.disabled, tone: "info" as VizTone },
              { key: "other", label: "Other", value: Math.max(0, p.total - p.healthy - p.degraded - p.unavailable - p.untested - p.disabled), tone: "violet" as VizTone },
            ].filter((s) => s.value > 0 || ["healthy", "unavailable"].includes(s.key))}
          />
        </div>
        <div className="v3-block">
          <div className="v3-block-title"><span>Recent ingestion runs</span><span className="muted">{okRuns}/{h.ingestion.recent_runs.length} ok</span></div>
          {runs.length ? (
            <StatusStrip label="Recent ingestion runs, oldest first" items={runs.map((r) => ({ key: String(r.id), tone: RUN_GLYPH(r.status), title: "Run " + r.id + " " + chainLabel(r.chain) + " " + r.status }))} />
          ) : <p className="note muted v3-note">No runs recorded.</p>}
          <ul className="v3-runlist" aria-label="Recent runs with errors">
            {h.ingestion.recent_runs.slice(0, 5).map((r) => (
              <li key={r.id}>
                <ChainIcon chain={r.chain} size={14} />
                <span>Run {r.id}</span>
                <Pill tone={RUN_GLYPH(r.status) === "idle" ? "idle" : (RUN_GLYPH(r.status) as "ok" | "warn" | "bad" | "info")}>{r.status}</Pill>
                <span className="muted">{fmtInt(r.rpc_calls)} RPC · {fmtInt(r.error_count)} err</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
      {jobs.length ? (
        <div className="v3-block">
          <div className="v3-block-title"><span>Scheduled jobs</span><span className="muted">{jobs.length} jobs</span></div>
          <ul className="v3-cards" aria-label="Scheduled job cards">
            {jobs.map((j) => {
              const tone: GlyphTone = j.consecutive_failures > 0 ? "bad" : j.last_run ? RUN_GLYPH(j.last_run.status) : "idle";
              return (
                <li key={j.job} className={"v3-card tone-" + tone}>
                  <div className="v3-card-head">
                    <StatusGlyph tone={tone} label={j.last_run ? j.last_run.status : "never run"} />
                    <span className="v3-card-title" title={j.description}>{humanize(j.job)}</span>
                    <Pill tone={j.running ? "info" : "idle"}>{j.running ? "running" : "idle"}</Pill>
                  </div>
                  <div className="v3-card-sub">every {fmtInt(j.interval_seconds)} s{j.contacts_providers ? " · contacts providers" : ""}</div>
                  <div className="v3-card-foot">
                    <span>{j.last_run ? "Last " + j.last_run.status : "Never run"}</span>
                    <span className={j.consecutive_failures ? "bad-text" : undefined}>{j.consecutive_failures} failures</span>
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}
    </section>
  );
}

/** Visual bars for the Parquet lake tables. */
export function LakeVisual({ lake }: { lake: LakeStatus }) {
  if (!lake.tables.length) return null;
  const maxRows = Math.max(...lake.tables.map((t) => t.rows), 1);
  const maxBytes = Math.max(...lake.tables.map((t) => t.bytes), 1);
  const verified = lake.tables.filter((t) => t.verified).length;
  const rows = lake.tables.reduce((s, t) => s + t.rows, 0);
  const bytes = lake.tables.reduce((s, t) => s + t.bytes, 0);
  return (
    <section className="v3-section" aria-label="Lake overview">
      <div className="v3-summary">
        <div className="v3-block">
          <div className="v3-block-title"><span>Rows per table</span><span className="muted">{fmtInt(rows)} rows · {fmtBytes(bytes)}</span></div>
          <ul className="hbar-list" aria-label="Lake rows per table">
            {lake.tables.map((t) => (
              <li key={t.table}>
                <span className="hbar-label mono" title={t.table}>{t.table + "\u2060"}</span>
                <MiniBar value={t.rows} max={maxRows} tone={t.verified ? "accent" : "bad"} />
                <span className="hbar-value">{fmtInt(t.rows)}</span>
              </li>
            ))}
          </ul>
        </div>
        <div className="v3-block">
          <div className="v3-block-title"><span>Integrity</span></div>
          <DonutSplit
            label="Lake tables verified"
            center={verified + "/" + lake.tables.length}
            segments={[
              { key: "ok", label: "Verified", value: verified, tone: "ok" },
              { key: "bad", label: "Problems", value: lake.tables.length - verified, tone: "bad" },
            ]}
          />
          <ul className="hbar-list" aria-label="Lake size per table">
            {lake.tables.map((t) => (
              <li key={t.table}>
                <span className="hbar-label mono" title={t.table}>{t.table + "\u2060"}</span>
                <MiniBar value={t.bytes} max={maxBytes} tone="violet" />
                <span className="hbar-value">{fmtBytes(t.bytes)}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}
