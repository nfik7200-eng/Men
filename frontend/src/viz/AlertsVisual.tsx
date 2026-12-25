import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { Alert, AlertChannels, AlertRule } from "../api/types";
import { Pill } from "../components/ui";
import { ChainIcon, Icon, StatusGlyph } from "./icons";
import { Distribution, DonutSplit, MiniBar, StatTiles, type VizTone } from "./summary";
import { fmtInt, fmtTime, humanize } from "../lib/format";
import { useApi } from "../lib/useApi";

const SEV_TONE: Record<string, VizTone> = { high: "bad", medium: "warn", low: "info" };

/** Visual summary at the top of the Alerts page: alert counts, rules and delivery channels. */
export function AlertsVisual() {
  const alerts = useApi(() => api.alerts({ limit: 200 }));
  const rules = useApi(api.alertRules);
  const channels = useApi(api.alertChannels);
  if (alerts.status !== "ready") return null;
  const items = alerts.data.items;
  const total = alerts.data.total;
  const unread = alerts.data.unread;
  const ruleList: AlertRule[] = rules.status === "ready" ? rules.data.items : [];
  const enabled = ruleList.filter((r) => r.enabled).length;
  const ch: AlertChannels | null = channels.status === "ready" ? channels.data : null;
  const sev = ["high", "medium", "low"].map((k) => ({ key: k, label: humanize(k), value: items.filter((a) => a.severity === k).length, tone: SEV_TONE[k] ?? "info" }));
  const days = new Map<string, number>();
  for (const a of items) if (a.created_at) days.set(a.created_at.slice(0, 10), (days.get(a.created_at.slice(0, 10)) ?? 0) + 1);
  const dayList = [...days.entries()].sort((a, b) => a[0].localeCompare(b[0])).slice(-14);
  const dayMax = Math.max(1, ...dayList.map((d) => d[1]));
  return (
    <section className="v3-section" aria-label="Alert overview">
      <StatTiles
        label="Alert totals"
        items={[
          { icon: "alerts", label: "Alerts", value: fmtInt(total), tone: "accent" },
          { icon: "anomaly", label: "Unread", value: fmtInt(unread), tone: unread ? "warn" : "idle", glyph: unread ? "warn" : "ok" },
          { icon: "check", label: "Rules enabled", value: rules.status === "ready" ? enabled + "/" + ruleList.length : "—", tone: enabled ? "ok" : "idle", glyph: enabled ? "ok" : "idle" },
          { icon: "web", label: "Channels", value: ch ? ch.available.length + "/" + (ch.available.length + Object.keys(ch.unavailable).length) : "—", tone: "info" },
        ]}
      />
      <div className="v3-summary-3">
        <div className="v3-block">
          <div className="v3-block-title"><span>Read state</span></div>
          <DonutSplit
            label="Alerts by read state"
            center={fmtInt(total)}
            segments={[
              { key: "unread", label: "Unread", value: unread, tone: "warn" },
              { key: "read", label: "Read", value: Math.max(0, total - unread), tone: "idle" },
            ]}
          />
        </div>
        <div className="v3-block">
          <Distribution label="Alerts by severity" segments={sev} />
          {dayList.length ? (
            <>
              <div className="v3-block-title"><span>Alerts per day</span></div>
              <div className="v3-spark" role="img" aria-label={"Alerts per day: " + dayList.map((d) => d[0] + " " + d[1]).join(", ")}>
                {dayList.map(([d, n]) => (
                  <span key={d} className="v3-spark-col" title={d + ": " + n}>
                    <span className={"v3-spark-bar hbar-h-" + Math.max(1, Math.round((n / dayMax) * 20))} />
                  </span>
                ))}
              </div>
            </>
          ) : (
            <p className="note muted v3-note">{total === 0 ? "No alerts raised yet." : null}</p>
          )}
        </div>
        <div className="v3-block">
          <div className="v3-block-title"><span>Rules</span><span className="muted">{enabled} enabled</span></div>
          {ruleList.length ? (
            <ul className="v3-rows" aria-label="Alert rule summary">
              {ruleList.map((r) => (
                <li key={r.id} className="v3-row v3-row-rule">
                  <StatusGlyph tone={r.enabled ? "ok" : "idle"} label={r.enabled ? "enabled" : "disabled"} />
                  <span className="v3-row-main">
                    <span className="v3-row-title">{r.name}</span>
                    <span className="v3-row-meta">
                      <span>≥ {r.min_severity}</span>
                      <span>{r.chains.length ? r.chains.map((c) => <ChainIcon key={c} chain={c} size={13} />) : "all chains"}</span>
                    </span>
                  </span>
                  <MiniBar value={r.min_score} max={100} tone={SEV_TONE[r.min_severity] ?? "info"} text={"min score " + r.min_score} />
                </li>
              ))}
            </ul>
          ) : <p className="note muted v3-note">{rules.status === "ready" ? "No alert rules, so no alert can be raised." : "…"}</p>}
          {ch ? (
            <>
              <div className="v3-block-title"><span>Delivery</span></div>
              <ul className="v3-channels" aria-label="Delivery channel status">
                {ch.available.map((c) => (
                  <li key={c}><StatusGlyph tone="ok" label="available" /><Icon name="web" size={14} /> {humanize(c)}</li>
                ))}
                {Object.entries(ch.unavailable).map(([c, why]) => (
                  <li key={c} title={why}><StatusGlyph tone="idle" label="not configured" /><Icon name="web" size={14} /> {humanize(c)} <span className="muted">off</span></li>
                ))}
              </ul>
            </>
          ) : null}
        </div>
      </div>
    </section>
  );
}

/** Visual rows for alerts on the current page. The table with its actions stays below. */
export function AlertRows({ items }: { items: Alert[] }) {
  if (!items.length) return null;
  return (
    <ul className="v3-rows" aria-label="Alerts on this page, visual list">
      {items.map((a) => (
        <li key={a.id} className="v3-row v3-row-alert">
          <span className={"sev-dot sev-" + a.severity} aria-hidden="true" />
          <Icon name="alerts" size={16} />
          <span className="v3-row-main">
            <Link to={"/signals/" + a.signal_id} className="v3-row-title">{a.title}</Link>
            <span className="v3-row-meta">
              <span>{humanize(a.severity)}</span>
              <span>{fmtTime(a.created_at)}</span>
              <span>{humanize(a.delivery)}</span>
            </span>
          </span>
          <Pill tone={a.read_at ? "idle" : "warn"}>{a.read_at ? "read" : "unread"}</Pill>
        </li>
      ))}
    </ul>
  );
}

