import type { ReactNode } from "react";
import { Donut, ProportionBar, type VizTone } from "./charts";
import { ChainIcon, Icon, StatusGlyph, type GlyphTone } from "./icons";

export type { VizTone };

/** Row of icon stat tiles. */
export function StatTiles({ label, items }: {
  label: string;
  items: { icon: string; label: string; value: ReactNode; tone?: VizTone; hint?: string | undefined; glyph?: GlyphTone | undefined }[];
}) {
  return (
    <div className="kpi-row v3-tiles" role="group" aria-label={label}>
      {items.map((it) => (
        <div className="kpi" key={it.label} title={it.hint ?? it.label}>
          <span className={"kpi-icon viz-fg-" + (it.tone ?? "accent")}>
            {it.glyph ? <StatusGlyph tone={it.glyph} label={it.label} /> : <Icon name={it.icon} size={18} />}
          </span>
          <span className="kpi-value">{it.value}</span>
          <span className="kpi-label">{it.label}</span>
          {it.hint ? <span className="kpi-hint">{it.hint}</span> : null}
        </div>
      ))}
    </div>
  );
}

/** Distribution: stacked bar + legend with counts and shares. */
export function Distribution({ label, segments }: {
  label: string;
  segments: { key: string; label: string; value: number; tone: VizTone }[];
}) {
  const total = segments.reduce((s, x) => s + Math.max(0, x.value), 0);
  return (
    <div className="v3-dist">
      <div className="v3-dist-head"><span className="cg-bar-title">{label}</span><span className="muted">{total} total</span></div>
      <ProportionBar label={label} segments={segments} />
      <ul className="legend-dots">
        {segments.map((s) => (
          <li key={s.key}><i className={"dot dot-" + s.tone} /> {s.label} <b>{s.value + "\u2060"}</b>{total > 0 ? <span className="muted"> · {Math.round((s.value / total) * 100)}%</span> : null}</li>
        ))}
      </ul>
    </div>
  );
}

/** Donut with a legend beside it. */
export function DonutSplit({ label, segments, center }: {
  label: string;
  segments: { key: string; label: string; value: number; tone: VizTone }[];
  center?: ReactNode;
}) {
  const total = segments.reduce((s, x) => s + Math.max(0, x.value), 0);
  // Donut draws one arc; for multi-segment splits draw concentric-free stacked arcs via stroke offsets.
  const r = 26, c = 2 * Math.PI * r;
  let acc = 0;
  return (
    <div className="v3-donut-split" role="group" aria-label={label}>
      <div className="donut">
        <svg viewBox="0 0 64 64" width="84" height="84" role="img" aria-label={label + ": " + segments.map((s) => s.label + " " + s.value).join(", ")}>
          <circle cx="32" cy="32" r={r} className="donut-track" />
          {total > 0 ? segments.map((s) => {
            const frac = Math.max(0, s.value) / total;
            const el = (
              <circle key={s.key} cx="32" cy="32" r={r} className={"donut-arc viz-stroke-" + s.tone}
                strokeDasharray={Math.max(0, frac * c - 1.5) + " " + c} strokeDashoffset={-acc * c} transform="rotate(-90 32 32)" />
            );
            acc += frac;
            return el;
          }) : null}
        </svg>
        <span className="donut-center" aria-hidden="true">{center ?? total}</span>
      </div>
      <ul className="legend-dots v3-legend-col">
        {segments.map((s) => (
          <li key={s.key}><i className={"dot dot-" + s.tone} /> {s.label} <b>{s.value + "\u2060"}</b></li>
        ))}
      </ul>
    </div>
  );
}

export { Donut };

const pct = (v: number, max: number) => (max > 0 ? Math.max(0, Math.min(20, Math.round((v / max) * 20))) : 0);

/** Small horizontal bar with a value, width from a fixed class scale (CSP-safe). */
export function MiniBar({ value, max, tone = "accent", text }: { value: number; max: number; tone?: VizTone; text?: string | undefined }) {
  return (
    <span className="mini-bar" title={text}>
      <span className="mini-bar-track"><span className={"mini-bar-fill hbar-w-" + pct(value, max) + " viz-bg-" + tone} /></span>
      {text ? <span className="mini-bar-text">{text}</span> : null}
    </span>
  );
}

/** Score ring 0..100. */
export function ScoreRing({ value, max = 100, tone = "accent", label }: { value: number; max?: number; tone?: VizTone; label: string }) {
  const r = 15, c = 2 * Math.PI * r;
  const frac = max > 0 ? Math.max(0, Math.min(1, value / max)) : 0;
  return (
    <span className="score-ring" title={label}>
      <svg viewBox="0 0 36 36" width="38" height="38" role="img" aria-label={label}>
        <circle cx="18" cy="18" r={r} className="donut-track score-track" />
        <circle cx="18" cy="18" r={r} className={"donut-arc score-arc viz-stroke-" + tone} strokeDasharray={frac * c + " " + c} transform="rotate(-90 18 18)" />
      </svg>
      <span className="score-ring-text" aria-hidden="true">{Math.round(value)}</span>
    </span>
  );
}

/** Usage gauge: used / cap. */
export function Gauge({ value, max, label, tone }: { value: number; max: number; label: string; tone?: VizTone }) {
  const frac = max > 0 ? value / max : 0;
  const t: VizTone = tone ?? (frac >= 0.9 ? "bad" : frac >= 0.7 ? "warn" : "ok");
  return (
    <span className="gauge">
      <Donut value={value} max={max} label={label} tone={t} center={max > 0 ? Math.round(frac * 100) + "%" : "—"} />
      <span className="gauge-label">{label}</span>
    </span>
  );
}

/** Latency indicator: bars whose height grows with latency, coloured by band. */
export function LatencyBars({ ms }: { ms: number | null }) {
  if (ms === null) return <span className="muted latency"><span className="latency-bars" aria-hidden="true">{[1, 2, 3, 4].map((i) => <i key={i} className={"lb lb-" + i} />)}</span>—</span>;
  const level = ms < 100 ? 4 : ms < 250 ? 3 : ms < 600 ? 2 : 1;
  const tone = level >= 3 ? "ok" : level === 2 ? "warn" : "bad";
  return (
    <span className={"latency viz-fg-" + tone} title={ms + " ms"}>
      <span className="latency-bars" aria-hidden="true">{[1, 2, 3, 4].map((i) => <i key={i} className={"lb lb-" + i + (i <= level ? " on" : "")} />)}</span>
      <span className="latency-text">{ms} ms</span>
    </span>
  );
}

export function ChainTag({ chain, text }: { chain: string; text?: string }) {
  return <span className="chain-tag"><ChainIcon chain={chain} size={16} />{text ?? chain}</span>;
}

/** Timeline strip of statuses (e.g. recent runs), oldest first. */
export function StatusStrip({ label, items }: { label: string; items: { key: string; tone: GlyphTone; title: string }[] }) {
  return (
    <div className="status-strip" role="img" aria-label={label + ": " + items.map((i) => i.title).join(", ")}>
      {items.map((i) => <span key={i.key} className={"status-cell status-cell-" + i.tone} title={i.title} />)}
    </div>
  );
}
