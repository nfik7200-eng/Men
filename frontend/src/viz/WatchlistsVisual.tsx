import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { Watchlist, WatchlistEntry, WatchlistSummary } from "../api/types";
import { ChainIcon, Icon } from "./icons";
import { Distribution, DonutSplit, MiniBar, ScoreRing, StatTiles, type VizTone } from "./summary";
import { chainLabel } from "../lib/address";
import { fmtInt, fmtTime, shortId } from "../lib/format";

const CHAIN_TONES: VizTone[] = ["info", "accent", "violet", "warn"];

function useAllLists(lists: WatchlistSummary[]): Watchlist[] | null {
  const key = lists.map((l) => l.id + ":" + l.entry_count + ":" + l.updated_at).join(",");
  const [data, setData] = useState<Watchlist[] | null>(null);
  useEffect(() => {
    let cancelled = false;
    Promise.all(lists.slice(0, 20).map((l) => api.watchlist(l.id).catch(() => null))).then((rs) => {
      if (!cancelled) setData(rs.filter((r): r is Watchlist => r !== null));
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return data;
}

const scoreOf = (note: string | null): number | null => {
  const m = note ? /score=([0-9.]+)/.exec(note) : null;
  return m ? Number(m[1]) : null;
};

/** Visual summary at the top of the Watchlists page. */
export function WatchlistsVisual({ lists }: { lists: WatchlistSummary[] }) {
  const full = useAllLists(lists);
  const entries: WatchlistEntry[] = (full ?? []).flatMap((l) => l.entries);
  const chains = [...new Set(entries.map((e) => e.chain))];
  const auto = entries.filter((e) => (e.note ?? "").startsWith("auto-promoted")).length;
  const maxList = Math.max(1, ...lists.map((l) => l.entry_count));
  const days = new Map<string, number>();
  for (const e of entries) days.set(e.added_at.slice(0, 10), (days.get(e.added_at.slice(0, 10)) ?? 0) + 1);
  const dayList = [...days.entries()].sort((a, b) => a[0].localeCompare(b[0])).slice(-14);
  const dayMax = Math.max(1, ...dayList.map((d) => d[1]));
  const scored = entries.map((e) => ({ e, s: scoreOf(e.note) })).filter((x): x is { e: WatchlistEntry; s: number } => x.s !== null).sort((a, b) => b.s - a.s).slice(0, 5);
  return (
    <section className="v3-section" aria-label="Watchlist overview">
      <StatTiles
        label="Watchlist totals"
        items={[
          { icon: "watchlists", label: "Lists", value: lists.length, tone: "accent" },
          { icon: "wallets", label: "Addresses", value: fmtInt(lists.reduce((s, l) => s + l.entry_count, 0)), tone: "info" },
          { icon: "chains", label: "Chains", value: full ? chains.length : "—", tone: "violet" },
          { icon: "signals", label: "Auto-promoted", value: full ? fmtInt(auto) : "—", tone: "ok" },
        ]}
      />
      {lists.length ? (
        <div className="v3-summary-3">
          <div className="v3-block">
            <div className="v3-block-title"><span>Entries per list</span></div>
            <ul className="hbar-list" aria-label="Entries per watchlist">
              {lists.map((l) => (
                <li key={l.id}>
                  <span className="hbar-label" title={l.name}><Icon name="watchlists" size={13} /> {l.name}</span>
                  <MiniBar value={l.entry_count} max={maxList} tone="accent" />
                  <span className="hbar-value">{fmtInt(l.entry_count)}</span>
                </li>
              ))}
            </ul>
          </div>
          <div className="v3-block">
            <div className="v3-block-title"><span>Entries by chain</span></div>
            {full ? (
              <DonutSplit
                label="Watchlist entries by chain"
                center={fmtInt(entries.length)}
                segments={chains.map((c, i) => ({ key: c, label: chainLabel(c), value: entries.filter((e) => e.chain === c).length, tone: CHAIN_TONES[i % CHAIN_TONES.length] ?? "info" }))}
              />
            ) : <p className="note muted v3-note" role="status">Loading entries…</p>}
            {full && entries.length ? (
              <Distribution
                label="How entries were added"
                segments={[
                  { key: "auto", label: "Auto-promoted", value: auto, tone: "ok" },
                  { key: "manual", label: "Other", value: entries.length - auto, tone: "idle" },
                ]}
              />
            ) : null}
          </div>
          <div className="v3-block">
            <div className="v3-block-title"><span>Added per day</span></div>
            {dayList.length ? (
              <div className="v3-spark" role="img" aria-label={"Entries added per day: " + dayList.map((d) => d[0] + " " + d[1]).join(", ")}>
                {dayList.map(([d, n]) => (
                  <span key={d} className="v3-spark-col" title={d + ": " + n}>
                    <span className={"v3-spark-bar hbar-h-" + Math.max(1, Math.round((n / dayMax) * 20))} />
                    <span className="v3-spark-label">{d.slice(5)}</span>
                  </span>
                ))}
              </div>
            ) : <p className="note muted v3-note">{full ? "No entries yet." : "…"}</p>}
            {scored.length ? (
              <>
                <div className="v3-block-title"><span>Top scored entries</span></div>
                <ul className="v3-rows" aria-label="Top scored watchlist entries">
                  {scored.map(({ e, s }) => (
                    <li key={e.id} className="v3-row v3-row-wl">
                      <ScoreRing value={s} tone={s >= 80 ? "ok" : "accent"} label={"Score " + s} />
                      <ChainIcon chain={e.chain} size={16} />
                      <Link to={"/wallets/" + e.chain + "/" + e.address} className="mono v3-row-title" title={e.address}>{shortId(e.address, 6)}</Link>
                      <span className="muted">{fmtTime(e.added_at).slice(0, 10)}</span>
                    </li>
                  ))}
                </ul>
              </>
            ) : null}
          </div>
        </div>
      ) : null}
    </section>
  );
}

/** Visual cards for the entries shown in a watchlist. The full table with its actions stays below. */
export function WatchlistEntryCards({ entries }: { entries: WatchlistEntry[] }) {
  if (!entries.length) return null;
  return (
    <ul className="v3-cards" aria-label="Watchlist entries, visual cards">
      {entries.slice(0, 12).map((e) => {
        const s = scoreOf(e.note);
        const reason = e.note ? e.note.replace(/^auto-promoted \(score=[0-9.]+, conf=[0-9.]+\):\s*/, "") : null;
        return (
          <li key={e.id} className="v3-card tone-info">
            <div className="v3-card-head">
              {s !== null ? <ScoreRing value={s} tone={s >= 80 ? "ok" : "accent"} label={"Score " + s} /> : <ChainIcon chain={e.chain} size={22} />}
              <Link to={"/wallets/" + e.chain + "/" + e.address} className="mono v3-card-title" title={e.address}>{shortId(e.address, 6)}</Link>
              <ChainIcon chain={e.chain} size={16} />
            </div>
            {reason ? <div className="v3-card-sub v3-clamp" title={e.note ?? undefined}>{reason}</div> : null}
            <div className="v3-card-foot"><span>{fmtTime(e.added_at)}</span><Link to={"/connections?chain=" + encodeURIComponent(e.chain) + "&address=" + encodeURIComponent(e.address)}>Graph</Link></div>
          </li>
        );
      })}
    </ul>
  );
}
