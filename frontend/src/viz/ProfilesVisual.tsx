import type { ProviderProfile } from "../api/types";
import { CONNECTIVITY } from "../pages/ProviderIntel";
import { Pill, type Tone } from "../components/ui";
import { ChainIcon, StatusGlyph, type GlyphTone } from "./icons";
import { Distribution, MiniBar, StatTiles, type VizTone } from "./summary";
import { chainLabel } from "../lib/address";

const glyph = (t: Tone): GlyphTone => t;

/** Visual summary of provider capability profiles, shown above the full profiles table. */
export function ProfilesVisual({ profiles }: { profiles: ProviderProfile[] }) {
  if (profiles.length === 0) return null;
  const conn = new Map<string, number>();
  for (const p of profiles) conn.set(p.connectivity, (conn.get(p.connectivity) ?? 0) + 1);
  const reachable = profiles.filter((p) => p.connectivity === "reachable").length;
  const supported = profiles.reduce((s, p) => s + (p.coverage?.supported ?? 0), 0);
  const total = profiles.reduce((s, p) => s + (p.coverage?.total ?? 0), 0);
  const probed = profiles.filter((p) => p.last_probe_at).length;
  return (
    <section className="v3-section" aria-label="Capability overview">
      <StatTiles
        label="Capability totals"
        items={[
          { icon: "providers", label: "RPC profiles", value: profiles.length, tone: "accent" },
          { icon: "check", label: "Reachable", value: reachable, tone: reachable ? "ok" : "idle", glyph: reachable ? "ok" : "idle" },
          { icon: "coverage", label: "Capabilities supported", value: total ? supported + "/" + total : "—", tone: "info" },
          { icon: "explorer", label: "Probed", value: probed + "/" + profiles.length, tone: "violet" },
        ]}
      />
      <div className="v3-summary">
        <div className="v3-block">
          <Distribution
            label="Connectivity"
            segments={[...conn.entries()].map(([k, v]) => ({
              key: k,
              label: CONNECTIVITY[k as keyof typeof CONNECTIVITY]?.label ?? k,
              value: v,
              tone: (CONNECTIVITY[k as keyof typeof CONNECTIVITY]?.tone ?? "idle") as VizTone,
            }))}
          />
        </div>
        <div className="v3-block">
          <div className="v3-block-title"><span>Capability coverage per provider</span></div>
          <ul className="hbar-list" aria-label="Capability coverage per provider">
            {profiles.map((p) => (
              <li key={p.id} title={p.name}>
                <span className="hbar-label"><ChainIcon chain={p.chain} size={14} /> {p.name}</span>
                <MiniBar value={p.coverage?.supported ?? 0} max={p.coverage?.total ?? 0} tone={p.connectivity === "reachable" ? "ok" : "info"} />
                <span className="hbar-value">{p.coverage ? p.coverage.supported + "/" + p.coverage.total : "—"}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
      <ul className="v3-cards" aria-label="Provider capability cards">
        {profiles.map((p) => {
          const meta = CONNECTIVITY[p.connectivity] ?? { label: p.connectivity, tone: "idle" as Tone };
          return (
            <li key={p.id} className={"v3-card tone-" + meta.tone}>
              <div className="v3-card-head">
                <ChainIcon chain={p.chain} size={20} />
                <span className="v3-card-title" title={p.name}>{p.name}</span>
                <StatusGlyph tone={glyph(meta.tone)} label={meta.label} />
              </div>
              <div className="v3-card-sub">{chainLabel(p.chain)} · {p.infrastructure ?? p.kind}</div>
              <MiniBar
                value={p.coverage?.supported ?? 0}
                max={p.coverage?.total ?? 0}
                tone={p.connectivity === "reachable" ? "ok" : "info"}
                text={p.coverage ? p.coverage.supported + "/" + p.coverage.total + " supported" : "not tested"}
              />
              <div className="v3-card-foot">
                <Pill tone={meta.tone}>{p.environment_restricted ? "Blocked by local environment" : meta.label}</Pill>
                <span>{p.configured ? "Configured" : p.authentication_required ? "Needs key" : "Not configured"}</span>
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
