import { api } from "../api/client";
import type { CollectorStatus, DetectorCatalogue } from "../api/types";
import { Pill } from "../components/ui";
import { ChainIcon, Icon, StatusGlyph, type GlyphTone } from "./icons";
import { Distribution, MiniBar, StatTiles, type VizTone } from "./summary";
import { chainLabel } from "../lib/address";
import { fmtInt, fmtTime, humanize } from "../lib/format";
import { useApi } from "../lib/useApi";

const STATUS_GLYPH: Record<string, GlyphTone> = { succeeded: "ok", partial: "warn", blocked: "warn", failed: "bad" };
const FAM_TONES: VizTone[] = ["accent", "info", "violet", "warn", "ok", "bad", "idle"];

function CollectorCard({ chain, s }: { chain: string; s: CollectorStatus | null }) {
  if (!s) {
    return (
      <li className="v3-card tone-idle">
        <div className="v3-card-head"><ChainIcon chain={chain} size={22} /><span className="v3-card-title">{chainLabel(chain)}</span></div>
        <div className="v3-card-sub">Collector status unavailable.</div>
      </li>
    );
  }
  const run = s.last_run;
  const tone: GlyphTone = run ? STATUS_GLYPH[run.status] ?? "idle" : "idle";
  const gaps = s.coverage_gaps?.length ?? 0;
  const evicted = (s as { coverage_gaps_evicted?: number }).coverage_gaps_evicted ?? 0;
  const pos = s.last_block_scanned ?? s.last_slot_scanned ?? null;
  const head = run && typeof run.finalized_head === "number" ? run.finalized_head : null;
  const behind = pos !== null && head !== null ? Math.max(0, head - pos) : null;
  const num = (k: string) => (run && typeof (run as Record<string, unknown>)[k] === "number" ? ((run as Record<string, unknown>)[k] as number) : null);
  const scanned = num("blocks_scanned") ?? num("slots_scanned");
  const seen = num("transactions_seen");
  const rpc = run && typeof run.rpc_calls === "number" ? run.rpc_calls : null;
  const cap = s.limits["max_rpc_calls_per_run"];
  return (
    <li className={"v3-card v3-card-wide tone-" + tone}>
      <div className="v3-card-head">
        <ChainIcon chain={chain} size={24} />
        <span className="v3-card-title">{chainLabel(chain)} collector</span>
        <StatusGlyph tone={tone} label={run ? run.status : "no run"} />
        <Pill tone={tone === "idle" ? "idle" : (tone as "ok" | "warn" | "bad")}>{run ? run.status : "no run yet"}</Pill>
      </div>
      <div className="v3-card-metrics">
        <span className="v3-metric"><span className="v3-metric-value mono">{pos !== null ? fmtInt(pos) : "—"}</span><span className="v3-metric-label">{s.last_slot_scanned !== undefined && s.last_slot_scanned !== null ? "Last slot" : "Last block"}</span></span>
        <span className="v3-metric"><span className="v3-metric-value">{behind !== null ? fmtInt(behind) : "—"}</span><span className="v3-metric-label">Behind head</span></span>
        <span className="v3-metric"><span className="v3-metric-value">{scanned !== null ? fmtInt(scanned) : "—"}</span><span className="v3-metric-label">Scanned last run</span></span>
        <span className="v3-metric"><span className="v3-metric-value">{seen !== null ? fmtInt(seen) : "—"}</span><span className="v3-metric-label">Tx seen</span></span>
        <span className="v3-metric"><span className="v3-metric-value">{gaps}{evicted ? " +" + evicted : ""}</span><span className="v3-metric-label">Coverage gaps</span></span>
        <span className="v3-metric"><span className="v3-metric-value">{s.not_covered.length}</span><span className="v3-metric-label">Not covered</span></span>
      </div>
      {rpc !== null && cap ? <MiniBar value={rpc} max={cap} tone={rpc / cap > 0.9 ? "warn" : "info"} text={fmtInt(rpc) + " / " + fmtInt(cap) + " RPC calls"} /> : null}
      <div className="v3-card-foot">
        <span>{run?.finished_at ? "Last run " + fmtTime(run.finished_at) : "No finished run"}</span>
        {gaps > 0 ? <span className="v3-gap"><Icon name="anomaly" size={13} /> gaps recorded</span> : <span>no gaps</span>}
      </div>
    </li>
  );
}

/** Visual summary at the top of the Coverage page. */
export function CoverageVisual({ catalogue }: { catalogue: DetectorCatalogue | null }) {
  const eth = useApi(api.ethereumCollector);
  const sol = useApi(api.solanaCollector);
  const e = eth.status === "ready" ? eth.data : null;
  const so = sol.status === "ready" ? sol.data : null;
  const dets = catalogue?.detectors ?? [];
  const fams = [...new Set(dets.map((d) => d.family))];
  const chainsWithGaps = [e, so].filter((s) => s && (s.coverage_gaps?.length ?? 0) > 0).length;
  return (
    <section className="v3-section" aria-label="Coverage overview">
      <StatTiles
        label="Coverage totals"
        items={[
          { icon: "coverage", label: "Detectors", value: catalogue ? dets.length : "—", tone: "accent" },
          { icon: "clusters", label: "Families", value: catalogue ? fams.length : "—", tone: "violet" },
          { icon: "anomaly", label: "Chains with gaps", value: chainsWithGaps + "/2", tone: chainsWithGaps ? "warn" : "ok", glyph: chainsWithGaps ? "warn" : "ok" },
          { icon: "shield", label: "Not-covered notes", value: (e?.not_covered.length ?? 0) + (so?.not_covered.length ?? 0), tone: "info" },
        ]}
      />
      <ul className="v3-cards v3-cards-2" aria-label="Collector cards">
        <CollectorCard chain="ethereum" s={e} />
        <CollectorCard chain="solana" s={so} />
      </ul>
      {dets.length ? (
        <div className="v3-summary">
          <div className="v3-block">
            <Distribution
              label="Detectors by family"
              segments={fams.map((f, i) => ({ key: f, label: humanize(f), value: dets.filter((d) => d.family === f).length, tone: FAM_TONES[i % FAM_TONES.length] ?? "info" }))}
            />
          </div>
          <div className="v3-block">
            <div className="v3-block-title"><span>Confidence cap per detector</span><span className="muted">1.00 = can be certain</span></div>
            <ul className="hbar-list" aria-label="Confidence cap per detector">
              {dets.map((d) => (
                <li key={d.id}>
                  <span className="hbar-label" title={d.title}>{d.title}</span>
                  <MiniBar value={d.confidence_cap} max={1} tone={d.confidence_cap >= 0.9 ? "ok" : d.confidence_cap >= 0.6 ? "accent" : "warn"} />
                  <span className="hbar-value">{d.confidence_cap.toFixed(2)}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      ) : null}
    </section>
  );
}

