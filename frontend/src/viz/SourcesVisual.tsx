import { api } from "../api/client";
import type { PriceRow, SourceStatus } from "../api/types";
import { Pill } from "../components/ui";
import { ChainIcon, Icon, StatusGlyph, type GlyphTone } from "./icons";
import { DonutSplit, Gauge, MiniBar, StatTiles } from "./summary";
import { chainLabel } from "../lib/address";
import { fmtTime } from "../lib/format";
import { useApi } from "../lib/useApi";

const gib = (b: number) => (b / 1024 ** 3).toFixed(b >= 10 * 1024 ** 3 ? 0 : 2) + " GiB";

function outcomeTone(s: SourceStatus): GlyphTone {
  if (!s.configured) return "idle";
  if (!s.last_outcome) return "info";
  return s.last_outcome === "ok" ? "ok" : "bad";
}

/** Visual summary at the top of the Data sources page: integration cards, prices, BigQuery usage. */
export function SourcesVisual() {
  const status = useApi(api.sources);
  const prices = useApi(api.prices);
  const usage = useApi(api.bigqueryUsage);
  if (status.status !== "ready") return null;
  const items = status.data.items;
  const ready = items.filter((s) => s.configured).length;
  const keyed = items.filter((s) => s.key_set).length;
  const used = items.reduce((s, x) => s + x.requests_today, 0);
  const priceRows: PriceRow[] = prices.status === "ready" ? prices.data.items : [];
  return (
    <section className="v3-section" aria-label="Data source overview">
      <StatTiles
        label="Data source totals"
        items={[
          { icon: "sources", label: "Integrations", value: items.length, tone: "accent" },
          { icon: "check", label: "Ready", value: ready + "/" + items.length, tone: ready ? "ok" : "idle", glyph: ready ? "ok" : "idle" },
          { icon: "shield", label: "Keys set", value: keyed, tone: "violet" },
          { icon: "explorer", label: "Requests today", value: used, tone: "info" },
        ]}
      />
      <ul className="v3-cards" aria-label="Integration cards">
        {items.map((s) => {
          const tone = outcomeTone(s);
          return (
            <li key={s.provider_id} className={"v3-card tone-" + tone}>
              <div className="v3-card-head">
                <Icon name="sources" size={18} />
                <span className="v3-card-title" title={s.name}>{s.name + "\u2060"}</span>
                <StatusGlyph tone={tone} label={s.configured ? (s.last_outcome ?? "not called yet") : "needs a key"} />
              </div>
              <div className="v3-card-foot">
                <Pill tone={s.configured ? "ok" : "idle"}>{s.configured ? (s.key_set ? "key set" : "keyless") : "needs a key"}{"\u2060"}</Pill>
                {s.requires_subscription ? <Pill tone="warn">paid plan</Pill> : null}
              </div>
              <MiniBar value={s.requests_today} max={s.daily_cap} tone={s.daily_cap && s.requests_today / s.daily_cap > 0.8 ? "warn" : "accent"} text={s.requests_today + " / " + s.daily_cap + " today"} />
              <div className="v3-card-sub">{s.last_outcome ? "Last call: " + s.last_outcome + (s.last_check_at ? " · " + fmtTime(s.last_check_at) : "") : "Never called"}</div>
            </li>
          );
        })}
      </ul>
      <div className="v3-summary">
        <div className="v3-block">
          <div className="v3-block-title"><span>Latest prices</span><span className="muted">provider-reported</span></div>
          {priceRows.length ? (
            <ul className="v3-prices" aria-label="Latest price tiles">
              {priceRows.map((p) => (
                <li key={p.chain + p.asset + p.currency} className="v3-price">
                  <ChainIcon chain={p.chain} size={26} />
                  <span className="v3-price-text">
                    <span className="v3-price-value">{p.price} <small>{p.currency.toUpperCase()}</small></span>
                    <span className="v3-price-label">{chainLabel(p.chain)} · {p.asset}</span>
                    <span className="v3-price-time">{p.provider_updated_at ? fmtTime(p.provider_updated_at) : "time not stated"}</span>
                  </span>
                </li>
              ))}
            </ul>
          ) : <p className="note muted v3-note">{prices.status === "ready" ? "No prices yet." : "…"}</p>}
        </div>
        <div className="v3-block">
          <div className="v3-block-title"><span>BigQuery this month</span></div>
          {usage.status === "ready" ? (
            <div className="v3-donut-split">
              <Gauge value={usage.data.bytes_processed} max={usage.data.monthly_max_bytes} label="Monthly scan" />
              <DonutSplit
                label="Integrations ready"
                center={ready + "/" + items.length}
                segments={[
                  { key: "ready", label: "Ready", value: ready, tone: "ok" },
                  { key: "key", label: "Needs a key", value: items.length - ready, tone: "idle" },
                ]}
              />
              <span className="note muted v3-note">{usage.data.month}: {gib(usage.data.bytes_processed)} of {gib(usage.data.monthly_max_bytes)} · {usage.data.queries} queries</span>
            </div>
          ) : <p className="note muted v3-note">{usage.status === "error" ? "BigQuery usage unavailable." : "…"}</p>}
        </div>
      </div>
    </section>
  );
}
