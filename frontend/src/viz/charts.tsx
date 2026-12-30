import type { ReactNode } from "react";
import { Icon } from "./icons";

export type VizTone = "ok" | "warn" | "bad" | "idle" | "info" | "accent" | "violet";

/** Horizontal proportion bar drawn with SVG rects (no inline styles, CSP-safe). */
export function ProportionBar({ label, segments }: {
  label: string;
  segments: { key: string; label: string; value: number; tone: VizTone }[];
}) {
  const total = segments.reduce((s, x) => s + Math.max(0, x.value), 0);
  let x = 0;
  return (
    <svg className="prop-bar" viewBox="0 0 100 6" preserveAspectRatio="none" role="img"
      aria-label={label + ": " + (segments.map((s) => s.label + " " + s.value).join(", ") || "no data")}>
      <rect x="0" y="0" width="100" height="6" rx="1.5" className="prop-track" />
      {total > 0 ? segments.map((s) => {
        const w = (Math.max(0, s.value) / total) * 100;
        const el = <rect key={s.key} x={x} y="0" width={w} height="6" className={"viz-" + s.tone}><title>{s.label + ": " + s.value}</title></rect>;
        x += w;
        return el;
      }) : null}
    </svg>
  );
}

/** Donut gauge: value / max as an arc, with the value in the middle. */
export function Donut({ value, max, label, tone = "accent", center }: {
  value: number; max: number; label: string; tone?: VizTone; center?: ReactNode;
}) {
  const r = 26;
  const c = 2 * Math.PI * r;
  const frac = max > 0 ? Math.min(1, Math.max(0, value / max)) : 0;
  return (
    <div className="donut">
      <svg viewBox="0 0 64 64" width="72" height="72" role="img" aria-label={label + ": " + value + " of " + max}>
        <circle cx="32" cy="32" r={r} className="donut-track" />
        <circle cx="32" cy="32" r={r} className={"donut-arc viz-stroke-" + tone} strokeDasharray={frac * c + " " + c} transform="rotate(-90 32 32)" />
      </svg>
      <span className="donut-center" aria-hidden="true">{center ?? value}</span>
    </div>
  );
}

/** KPI tile: icon, big number, short label. */
export function Kpi({ icon, label, value, hint, tone = "accent", to }: {
  icon: string; label: string; value: ReactNode; hint?: string | undefined; tone?: VizTone; to?: string | undefined;
}) {
  const body = (
    <>
      <span className={"kpi-icon viz-fg-" + tone}><Icon name={icon} size={18} /></span>
      <span className="kpi-value">{value}</span>
      <span className="kpi-label">{label}</span>
      {hint ? <span className="kpi-hint">{hint}</span> : null}
    </>
  );
  return to ? <a className="kpi kpi-link" href={to} title={hint ?? label}>{body}</a> : <div className="kpi" title={hint ?? label}>{body}</div>;
}
