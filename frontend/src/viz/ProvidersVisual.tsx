import type { Provider } from "../api/types";
import { lifecycleLabel, lifecycleTone } from "../pages/Providers";
import { Pill } from "../components/ui";
import { ChainIcon, StatusGlyph, type GlyphTone } from "./icons";
import { Distribution, LatencyBars, StatTiles, type VizTone } from "./summary";
import { chainLabel } from "../lib/address";
import { fmtInt, fmtTime, humanize } from "../lib/format";

const toneOf = (t: string): GlyphTone => (t === "ok" || t === "warn" || t === "bad" || t === "info" ? t : "idle");

/** Visual summary for the Providers page: state tiles, distribution and a card per provider. */
export function ProvidersVisual({ providers }: { providers: Provider[] }) {
  const count = (k: string) => providers.filter((p) => p.lifecycle === k).length;
  const withLatency = providers.filter((p) => p.last_latency_ms !== null);
  const median = (() => {
    const xs = withLatency.flatMap((p) => (p.last_latency_ms === null ? [] : [p.last_latency_ms])).sort((a, b) => a - b);
    if (!xs.length) return null;
    const m = Math.floor(xs.length / 2);
    const hi = xs[m] ?? 0;
    const lo = xs[Math.max(0, m - 1)] ?? hi;
    return xs.length % 2 ? hi : Math.round((lo + hi) / 2);
  })();
  const states = [...new Set(providers.map((p) => p.lifecycle))];
  const order = ["healthy", "degraded", "unavailable", "adapter_available", "registered", "untested", "disabled"];
  states.sort((a, b) => (order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99));
  const segs = states.map((k) => ({
    key: k,
    label: k in lifecycleLabel ? lifecycleLabel[k as keyof typeof lifecycleLabel] : humanize(k),
    value: count(k),
    tone: (k in lifecycleTone ? lifecycleTone[k as keyof typeof lifecycleTone] : "idle") as VizTone,
  }));
  const chains = [...new Set(providers.flatMap((p) => p.chains))];
  const sorted = [...providers].sort((a, b) => {
    const rank = (p: Provider) => (p.lifecycle === "healthy" ? 0 : p.lifecycle === "degraded" ? 1 : p.lifecycle === "unavailable" ? 3 : 2);
    return rank(a) - rank(b) || a.id.localeCompare(b.id);
  });
  return (
    <section className="v3-section" aria-label="Provider overview">
      <StatTiles
        label="Provider totals"
        items={[
          { icon: "providers", label: "Registered", value: fmtInt(providers.length), tone: "accent" },
          { icon: "check", label: "Healthy", value: fmtInt(count("healthy")), tone: "ok", glyph: count("healthy") > 0 ? "ok" : "idle" },
          { icon: "warning", label: "Unavailable", value: fmtInt(count("unavailable")), tone: count("unavailable") ? "bad" : "idle", glyph: count("unavailable") ? "bad" : "idle" },
          { icon: "providers", label: "Disabled", value: fmtInt(count("disabled")), tone: "info" },
          { icon: "explorer", label: "Median latency", value: median === null ? "—" : median + " ms", tone: "violet", hint: withLatency.length + " providers with a measured latency" },
        ]}
      />
      <div className="v3-summary">
        <div className="v3-block">
          <Distribution label="Providers by state" segments={segs} />
        </div>
        <div className="v3-block">
          <Distribution
            label="Providers by chain"
            segments={chains.map((c, i) => ({
              key: c,
              label: chainLabel(c),
              value: providers.filter((p) => p.chains.includes(c)).length,
              tone: (["info", "accent", "violet"] as VizTone[])[i % 3] ?? "info",
            }))}
          />
        </div>
      </div>
      <div className="v3-block">
        <div className="v3-block-title"><span>Provider cards</span><span className="muted">Latency bars: more bars = faster</span></div>
        <ul className="v3-cards" aria-label="Provider cards">
          {sorted.map((p) => {
            const tone = toneOf(lifecycleTone[p.lifecycle] ?? "idle");
            return (
              <li key={p.id} className={"v3-card tone-" + tone}>
                <div className="v3-card-head">
                  {p.chains.length === 1 && p.chains[0] ? <ChainIcon chain={p.chains[0]} size={20} /> : <StatusGlyph tone={tone} label={lifecycleLabel[p.lifecycle] ?? p.lifecycle} />}
                  <span className="v3-card-title" title={p.name}>{p.name}</span>
                  <Pill tone={lifecycleTone[p.lifecycle] ?? "idle"}>{lifecycleLabel[p.lifecycle] ?? p.lifecycle}</Pill>
                </div>
                <div className="v3-card-sub mono">{p.id}{p.endpoint_host ? " · " + p.endpoint_host : ""}</div>
                <div className="v3-card-foot">
                  <LatencyBars ms={p.last_latency_ms} />
                  <span title="Last success">{p.last_success_at ? fmtTime(p.last_success_at) : "no success yet"}</span>
                </div>
              </li>
            );
          })}
        </ul>
      </div>
    </section>
  );
}
