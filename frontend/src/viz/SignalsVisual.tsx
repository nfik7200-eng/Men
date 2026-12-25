import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { Signal, SignalStatus } from "../api/types";
import { ChainIcon } from "./icons";
import { Distribution, DonutSplit, MiniBar, ScoreRing, StatTiles, type VizTone } from "./summary";
import { chainLabel } from "../lib/address";
import { fmtInt, humanize as humanizeRaw, shortId } from "../lib/format";
const humanize = (s: string | null | undefined) => humanizeRaw(s ?? "unknown");

const STATUSES: { key: SignalStatus; tone: VizTone }[] = [
  { key: "open", tone: "accent" },
  { key: "promoted", tone: "ok" },
  { key: "dismissed", tone: "idle" },
  { key: "invalidated", tone: "bad" },
  { key: "expired", tone: "warn" },
];
const SEV_TONE: Record<string, VizTone> = { high: "bad", medium: "warn", low: "info" };
const CHAIN_TONES: VizTone[] = ["info", "accent", "violet", "warn"];
const PAGE = 200;

type Overview = { totals: Record<string, number>; open: Signal[]; complete: boolean };

/** Status totals (one cheap count per status) plus the open signals, paged 200 at a time. */
function useSignalOverview(refreshKey: string | number): Overview | null | "error" {
  const [state, setState] = useState<Overview | null | "error">(null);
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const counts = await Promise.all(STATUSES.map((s) => api.signals({ status: s.key, limit: 1 })));
        const totals: Record<string, number> = {};
        STATUSES.forEach((s, i) => (totals[s.key] = counts[i]?.total ?? 0));
        const open: Signal[] = [];
        const total = totals["open"] ?? 0;
        let complete = true;
        for (let off = 0; off < total; off += PAGE) {
          const page = await api.signals({ status: "open", limit: PAGE, offset: off });
          open.push(...page.items);
          if (page.items.length === 0) break;
          if (off + PAGE >= 4000) { complete = open.length >= total; break; }
        }
        if (!cancelled) setState({ totals, open, complete: complete && open.length >= total });
      } catch {
        if (!cancelled) setState("error");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [refreshKey]);
  return state;
}

function countBy<T>(items: T[], key: (x: T) => string): [string, number][] {
  const m = new Map<string, number>();
  for (const x of items) m.set(key(x), (m.get(key(x)) ?? 0) + 1);
  return [...m.entries()].sort((a, b) => b[1] - a[1]);
}

const sevGlyph = (s: string) => "sev-dot sev-" + (s === "high" || s === "medium" || s === "low" ? s : "low");

/** Visual rows for the signals on the current page. The full table stays below. */
export function SignalRows({ items }: { items: Signal[] }) {
  if (items.length === 0) return null;
  return (
    <ul className="v3-rows" aria-label="Signals on this page, visual list">
      {items.map((s) => (
        <li key={s.id} className="v3-row v3-row-signal">
          <ScoreRing value={s.score} tone={SEV_TONE[s.severity] ?? "accent"} label={"Score " + Math.round(s.score) + ", " + s.severity + " severity"} />
          <span className={sevGlyph(s.severity)} aria-hidden="true" />
          <span className="v3-row-main">
            <Link to={"/signals/" + s.id} className="v3-row-title">{s.title}</Link>
            <span className="v3-row-meta">
              <span className="chain-tag"><ChainIcon chain={s.chain} size={14} /> {chainLabel(s.chain)}</span>
              <span>{humanize(s.severity)}</span>
              <span>{s.detector.id}</span>
              <span>{humanize(s.review_state)}</span>
              {s.occurrences > 1 ? <span>×{fmtInt(s.occurrences)}</span> : null}
            </span>
          </span>
          <span className="v3-row-side">
            <MiniBar value={s.confidence} max={1} tone="violet" text={"conf " + Math.round(s.confidence * 100) + "%"} />
          </span>
        </li>
      ))}
    </ul>
  );
}

/** Visual summary at the top of the Signals page. */
export function SignalsVisual({ refreshKey }: { refreshKey: string | number }) {
  const ov = useSignalOverview(refreshKey);
  if (ov === null) return <p className="note" role="status">Summarising signals…</p>;
  if (ov === "error") return null;
  const all = STATUSES.reduce((s, x) => s + (ov.totals[x.key] ?? 0), 0);
  if (all === 0) return null;
  const open = ov.open;
  const sev = ["high", "medium", "low"].map((k) => ({ key: k, label: humanize(k), value: open.filter((s) => s.severity === k).length, tone: SEV_TONE[k] ?? "info" }));
  const chains = countBy(open, (s) => s.chain);
  const families = countBy(open, (s) => s.family).slice(0, 6);
  const famMax = families[0]?.[1] ?? 0;
  const review = countBy(open, (s) => s.review_state);
  const scope = ov.complete ? fmtInt(open.length) + " open" : "first " + fmtInt(open.length) + " open";
  return (
    <section className="v3-section" aria-label="Signal overview">
      <StatTiles
        label="Signal totals"
        items={[
          { icon: "signals", label: "Open", value: fmtInt(ov.totals["open"] ?? 0), tone: "accent" },
          { icon: "check", label: "Promoted", value: fmtInt(ov.totals["promoted"] ?? 0), tone: "ok", glyph: "ok" },
          { icon: "anomaly", label: "High severity", value: fmtInt(sev[0]?.value ?? 0), tone: sev[0]?.value ? "bad" : "idle", hint: "open signals" },
          { icon: "alerts", label: "Dismissed", value: fmtInt(ov.totals["dismissed"] ?? 0), tone: "idle" },
          { icon: "explorer", label: "Expired", value: fmtInt(ov.totals["expired"] ?? 0), tone: "warn" },
        ]}
      />
      <div className="v3-summary-3">
        <div className="v3-block">
          <Distribution label="All signals by status" segments={STATUSES.map((s) => ({ key: s.key, label: humanize(s.key), value: ov.totals[s.key] ?? 0, tone: s.tone }))} />
          <div className="v3-block-title"><span>Open by severity</span><span className="muted">{scope}</span></div>
          <Distribution label="Open signals by severity" segments={sev} />
        </div>
        <div className="v3-block">
          <div className="v3-block-title"><span>Open by chain</span><span className="muted">{scope}</span></div>
          <DonutSplit
            label="Open signals by chain"
            center={fmtInt(open.length)}
            segments={chains.map(([c, n], i) => ({ key: c, label: chainLabel(c), value: n, tone: CHAIN_TONES[i % CHAIN_TONES.length] ?? "info" }))}
          />
          <div className="v3-block-title"><span>Review state</span></div>
          <Distribution label="Open signals by review state" segments={review.map(([k, n], i) => ({ key: k, label: humanize(k), value: n, tone: (["idle", "ok", "info", "warn", "violet"] as VizTone[])[i % 5] ?? "idle" }))} />
        </div>
        <div className="v3-block">
          <div className="v3-block-title"><span>Open by family</span><span className="muted">{scope}</span></div>
          <ul className="hbar-list" aria-label="Open signals by family">
            {families.map(([f, n]) => (
              <li key={f}>
                <span className="hbar-label" title={f}>{humanize(f)}</span>
                <MiniBar value={n} max={famMax} tone="violet" />
                <span className="hbar-value">{fmtInt(n)}</span>
              </li>
            ))}
          </ul>
          <div className="v3-block-title"><span>Top detectors</span></div>
          <ul className="hbar-list" aria-label="Top detectors among open signals">
            {countBy(open, (s) => s.detector.id).slice(0, 5).map(([d, n], _i, arr) => (
              <li key={d}>
                <span className="hbar-label mono" title={d}>{shortId(d, 12)}</span>
                <MiniBar value={n} max={arr[0]?.[1] ?? 0} tone="accent" />
                <span className="hbar-value">{fmtInt(n)}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}

