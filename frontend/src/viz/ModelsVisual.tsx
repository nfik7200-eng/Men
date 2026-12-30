import { api } from "../api/client";
import type { ContinuousDecision, RankingRun, RankingStatus } from "../api/types";
import { Pill } from "../components/ui";
import { ChainIcon, Icon, StatusGlyph, type GlyphTone } from "./icons";
import { DonutSplit, MiniBar, StatTiles, type VizTone } from "./summary";
import { chainLabel } from "../lib/address";
import { fmtInt, fmtTime, humanize } from "../lib/format";
import { useApi } from "../lib/useApi";

const METRICS: { key: "precision" | "recall" | "f1" | "pr_auc" | "precision_at_10"; label: string; tone: VizTone }[] = [
  { key: "precision", label: "Precision", tone: "accent" },
  { key: "recall", label: "Recall", tone: "info" },
  { key: "f1", label: "F1", tone: "violet" },
  { key: "pr_auc", label: "PR-AUC", tone: "ok" },
  { key: "precision_at_10", label: "P@10", tone: "warn" },
];

function prAuc(m: ContinuousDecision["challenger"] | undefined): number | null {
  if (!m) return null;
  const anyM = m as unknown as { macro_pr_auc?: number | null; metrics?: { macro_pr_auc?: number | null } };
  return anyM.metrics?.macro_pr_auc ?? anyM.macro_pr_auc ?? null;
}

function GateBars({ chain, positive, negative, needed, ready }: { chain: string; positive: number; negative: number; needed: number; ready: boolean }) {
  return (
    <li className={"v3-card tone-" + (ready ? "ok" : "warn")}>
      <div className="v3-card-head">
        <ChainIcon chain={chain} size={20} />
        <span className="v3-card-title">{chainLabel(chain)}</span>
        <StatusGlyph tone={ready ? "ok" : "warn"} label={ready ? "ready" : "not ready"} />
        <Pill tone={ready ? "ok" : "warn"}>{ready ? "ready" : "not ready"}</Pill>
      </div>
      <div className="v3-gate"><span>Confirmed</span><MiniBar value={positive} max={needed} tone="ok" text={positive + " / " + needed} /></div>
      <div className="v3-gate"><span>Rejected</span><MiniBar value={negative} max={needed} tone="bad" text={negative + " / " + needed} /></div>
    </li>
  );
}

/** Visual summary at the top of the Models page. */
export function ModelsVisual({ status, latest }: { status: RankingStatus | null; latest: RankingRun | null }) {
  const cont = useApi(() => api.continuousTraining(), []);
  const runs = useApi(() => api.rankingRuns(), []);
  const gateChains = status ? Object.entries(status.gate.chains) : [];
  const labels = status ? Object.values(status.labels).reduce((s, l) => s + l.positive + l.negative, 0) : 0;
  const contItems = cont.status === "ready" ? cont.data.items : [];
  const run = latest ?? null;
  const scorerRows = run && run.status === "completed" ? Object.entries(run.scorers ?? {}) : [];
  return (
    <section className="v3-section" aria-label="Model overview">
      <StatTiles
        label="Model totals"
        items={[
          { icon: "models", label: "Supervised ranker", value: status ? (status.supervised === "ready" ? "Ready" : "Not ready") : "—", tone: status?.supervised === "ready" ? "ok" : "warn", glyph: status?.supervised === "ready" ? "ok" : "warn" },
          { icon: "findings", label: "Snapshots", value: status ? fmtInt(status.snapshots) : "—", tone: "accent" },
          { icon: "label", label: "Verified labels", value: status ? fmtInt(labels) : "—", tone: "violet" },
          { icon: "explorer", label: "Evaluations", value: runs.status === "ready" ? fmtInt(runs.data.items.length) : "—", tone: "info" },
          { icon: "settings", label: "Auto retraining", value: cont.status === "ready" ? (cont.data.enabled ? "On" : "Off") : "—", tone: cont.status === "ready" && cont.data.enabled ? "ok" : "idle", glyph: cont.status === "ready" && cont.data.enabled ? "ok" : "idle" },
        ]}
      />
      <div className="v3-summary">
        <div className="v3-block">
          <div className="v3-block-title"><span>Supervised gate</span><span className="muted">{status ? status.gate.needed_per_class + " labels each" : ""}</span></div>
          {gateChains.length ? (
            <ul className="v3-cards" aria-label="Supervised gate per chain">
              {gateChains.map(([chain, g]) => <GateBars key={chain} chain={chain} positive={g.positive} negative={g.negative} needed={g.needed_per_class} ready={g.supervised_ready} />)}
            </ul>
          ) : (
            <>
              <DonutSplit label="Verified labels" center="0" segments={[{ key: "none", label: "No verified labels yet", value: 0, tone: "idle" }]} />
              <p className="note muted v3-note">{status ? "Needs " + status.gate.needed_per_class + " confirmed and " + status.gate.needed_per_class + " rejected per chain." : "…"}</p>
            </>
          )}
        </div>
        <div className="v3-block">
          <div className="v3-block-title"><span>Retraining decisions</span><span className="muted">{cont.status === "ready" ? "every " + cont.data.interval_hours + " h" : ""}</span></div>
          {contItems.length ? (
            <ul className="v3-cards" aria-label="Retraining decision cards">
              {contItems.map((m) => {
                const d = m.last_decision;
                const decision = d ? d.decision : null;
                const tone: GlyphTone = m.error ? "bad" : decision === "promoted" ? "ok" : decision ? "info" : "idle";
                const ch = prAuc(d?.challenger);
                const cp = prAuc(d?.champion);
                return (
                  <li key={m.kind + ":" + m.chain} className={"v3-card tone-" + tone}>
                    <div className="v3-card-head">
                      <ChainIcon chain={m.chain} size={20} />
                      <span className="v3-card-title">{humanize(m.kind)}</span>
                      <StatusGlyph tone={tone} label={m.error ?? (decision ? humanize(decision) : "no decision")} />
                    </div>
                    <div className="v3-card-sub">{chainLabel(m.chain)} · {m.error ? m.error : decision ? humanize(decision) : "No decision yet"}{d?.time ? " · " + fmtTime(d.time) : ""}</div>
                    {ch !== null ? <div className="v3-gate"><span>Challenger</span><MiniBar value={ch} max={1} tone="violet" text={"PR-AUC " + ch.toFixed(2)} /></div> : null}
                    {cp !== null ? <div className="v3-gate"><span>Champion</span><MiniBar value={cp} max={1} tone="accent" text={"PR-AUC " + cp.toFixed(2)} /></div> : null}
                    {m.examples_at_last_decision !== null ? <div className="v3-card-foot"><span>{fmtInt(m.examples_at_last_decision)} examples</span></div> : null}
                  </li>
                );
              })}
            </ul>
          ) : <p className="note muted v3-note">{cont.status === "ready" ? "No models." : "…"}</p>}
        </div>
      </div>
      {scorerRows.length ? (
        <div className="v3-block">
          <div className="v3-block-title"><span>Scorer comparison</span><span className="muted">latest evaluation</span></div>
          <ul className="v3-cards" aria-label="Scorer comparison cards">
            {scorerRows.map(([name, s]) => (
              <li key={name} className={"v3-card tone-" + (s.status === "evaluated" ? "ok" : "idle")}>
                <div className="v3-card-head"><Icon name="models" size={18} /><span className="v3-card-title">{humanize(name)}</span><Pill tone={s.status === "evaluated" ? "ok" : "idle"}>{humanize(s.status)}</Pill></div>
                {METRICS.map((mt) => {
                  const v = s[mt.key];
                  return <div key={mt.key} className="v3-gate"><span>{mt.label}</span><MiniBar value={typeof v === "number" ? v : 0} max={1} tone={mt.tone} text={typeof v === "number" ? v.toFixed(2) : "—"} /></div>;
                })}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
