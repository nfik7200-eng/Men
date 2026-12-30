import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { WalletSummary, WorthyWalletItem, WorthyWalletsReport } from "../api/types";
import { Pill } from "../components/ui";
import { ChainIcon } from "./icons";
import { Distribution, DonutSplit, MiniBar, ScoreRing, StatTiles, type VizTone } from "./summary";
import { chainLabel } from "../lib/address";
import { fmtInt, fmtTime, humanize, shortId } from "../lib/format";

const CHAIN_TONES: VizTone[] = ["info", "accent", "violet", "warn"];
const PAGE = 200;
const MAX_PAGES = 60;

type Census = { items: WalletSummary[]; total: number; complete: boolean };

/** Walk the wallet list (200 per page, the API maximum) to count wallets by chain and activity. */
function useWalletCensus(): Census | null | "error" {
  const [state, setState] = useState<Census | null | "error">(null);
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const items: WalletSummary[] = [];
        let total = 0;
        let complete = true;
        for (let p = 0; p < MAX_PAGES; p++) {
          const page = await api.wallets(PAGE, p * PAGE);
          total = page.total;
          items.push(...page.items);
          if (items.length >= total || page.items.length === 0) break;
          if (p === MAX_PAGES - 1) complete = false;
        }
        if (!cancelled) setState({ items, total, complete });
      } catch {
        if (!cancelled) setState("error");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);
  return state;
}

const ACTIVITY = [
  { key: "0", label: "No transactions", test: (n: number) => n === 0 },
  { key: "1", label: "1–5", test: (n: number) => n >= 1 && n <= 5 },
  { key: "2", label: "6–20", test: (n: number) => n >= 6 && n <= 20 },
  { key: "3", label: "21–100", test: (n: number) => n >= 21 && n <= 100 },
  { key: "4", label: "100+", test: (n: number) => n > 100 },
];

/** Visual summary of stored wallets: totals, chain split, activity spread. */
export function StoredWalletsVisual() {
  const census = useWalletCensus();
  if (census === null) return <p className="note" role="status">Counting stored wallets…</p>;
  if (census === "error" || census.items.length === 0) return null;
  const { items, total, complete } = census;
  const chains = [...new Set(items.map((w) => w.chain))];
  const txs = items.reduce((s, w) => s + w.transaction_count, 0);
  const transfers = items.reduce((s, w) => s + w.transfer_count, 0);
  const active = items.filter((w) => w.transaction_count > 0).length;
  const top = [...items].sort((a, b) => b.transaction_count - a.transaction_count).slice(0, 8);
  const maxTop = top[0]?.transaction_count ?? 0;
  const scope = complete ? "all " + fmtInt(items.length) + " stored wallets" : "first " + fmtInt(items.length) + " of " + fmtInt(total);
  return (
    <section className="v3-section" aria-label="Stored wallet overview">
      <StatTiles
        label="Stored wallet totals"
        items={[
          { icon: "wallets", label: "Wallets stored", value: fmtInt(total), tone: "accent" },
          { icon: "chains", label: "Chains", value: chains.length, tone: "info" },
          { icon: "transactions", label: "With transactions", value: fmtInt(active), tone: "ok", hint: scope },
          { icon: "transfers", label: "Avg tx per wallet", value: items.length ? (txs / items.length).toFixed(1) : "—", tone: "violet", hint: fmtInt(txs) + " transactions, " + fmtInt(transfers) + " transfers across " + scope },
        ]}
      />
      <div className="v3-summary-3">
        <div className="v3-block">
          <div className="v3-block-title"><span>Wallets by chain</span><span className="muted">{scope}</span></div>
          <DonutSplit
            label="Wallets by chain"
            center={fmtInt(items.length)}
            segments={chains.map((c, i) => ({ key: c, label: chainLabel(c), value: items.filter((w) => w.chain === c).length, tone: CHAIN_TONES[i % CHAIN_TONES.length] ?? "info" }))}
          />
        </div>
        <div className="v3-block">
          <div className="v3-block-title"><span>Transactions per wallet</span><span className="muted">{scope}</span></div>
          <ul className="hbar-list" aria-label="Transactions per wallet">
            {ACTIVITY.map((b, i) => {
              const n = items.filter((w) => b.test(w.transaction_count)).length;
              return (
                <li key={b.key}>
                  <span className="hbar-label">{b.label}</span>
                  <MiniBar value={n} max={items.length} tone={(["idle", "info", "accent", "violet", "ok"] as VizTone[])[i] ?? "info"} />
                  <span className="hbar-value">{fmtInt(n)}</span>
                </li>
              );
            })}
          </ul>
        </div>
        <div className="v3-block">
          <div className="v3-block-title"><span>Most active wallets</span><span className="muted">by transactions</span></div>
          <ul className="hbar-list" aria-label="Most active wallets">
            {top.map((w) => (
              <li key={w.chain + ":" + w.address}>
                <span className="hbar-label">
                  <ChainIcon chain={w.chain} size={14} />{" "}
                  <Link to={"/wallets/" + w.chain + "/" + w.address} className="mono" title={w.address}>{shortId(w.address, 5)}</Link>
                </span>
                <MiniBar value={w.transaction_count} max={maxTop} tone="accent" />
                <span className="hbar-value">{fmtInt(w.transaction_count)}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}

const TIER_TONE: Record<string, VizTone> = { ELITE: "ok", WORTHY: "info", WATCH: "warn", NOISE: "idle" };
const BREAKDOWN: { key: keyof WorthyWalletItem["score_breakdown"]; label: string; tone: VizTone }[] = [
  { key: "early_entry_edge", label: "Early", tone: "accent" },
  { key: "win_rate_profit_factor", label: "Perf", tone: "info" },
  { key: "hold_discipline", label: "Hold", tone: "violet" },
  { key: "smart_money_cooccurrence", label: "Co-occur", tone: "warn" },
  { key: "clean_forensics_diversity", label: "Clean", tone: "ok" },
];

/** Visual summary of the worthy-wallet qualifier: tiers, exclusions and top scored wallets as cards. */
export function WorthyVisual({ report }: { report: WorthyWalletsReport }) {
  const tiers = ["ELITE", "WORTHY", "WATCH", "NOISE"].filter((t) => t in report.tier_counts);
  const excluded = Object.entries(report.excluded_summary).sort((a, b) => b[1] - a[1]);
  const top = report.wallets.slice(0, 6);
  return (
    <section className="v3-section" aria-label="Worthy wallet overview">
      <StatTiles
        label="Qualifier totals"
        items={[
          { icon: "wallets", label: "Evaluated", value: fmtInt(report.stats.total_evaluated), tone: "accent" },
          { icon: "check", label: "Qualified", value: fmtInt(report.stats.qualified_count), tone: "ok", glyph: "ok" },
          { icon: "shield", label: "Noise excluded", value: fmtInt(report.stats.excluded_count), tone: "idle" },
          { icon: "clusters", label: "Sybil flagged", value: fmtInt(report.stats.sybil_wallets_detected), tone: "warn" },
        ]}
      />
      <div className="v3-summary">
        <div className="v3-block">
          <Distribution
            label="Wallets by tier"
            segments={tiers.map((t) => ({ key: t, label: humanize(t.toLowerCase()), value: report.tier_counts[t] ?? 0, tone: TIER_TONE[t] ?? "idle" }))}
          />
        </div>
        <div className="v3-block">
          <Distribution
            label="Exclusion reasons"
            segments={excluded.map((e, i) => ({ key: e[0], label: humanize(e[0]), value: e[1], tone: (["idle", "warn", "bad", "violet", "info"] as VizTone[])[i % 5] ?? "idle" }))}
          />
        </div>
      </div>
      {top.length > 0 ? (
        <ul className="v3-cards" aria-label="Top worthy wallets">
          {top.map((w) => (
            <li key={w.chain + ":" + w.address} className={"v3-card tone-" + (TIER_TONE[w.tier] === "idle" ? "info" : TIER_TONE[w.tier] ?? "info")}>
              <div className="v3-card-head">
                <ScoreRing value={w.score} tone={TIER_TONE[w.tier] ?? "accent"} label={"Score " + w.score.toFixed(1)} />
                <Link to={"/wallets/" + w.chain + "/" + encodeURIComponent(w.address)} className="mono v3-card-title" title={w.address}>{shortId(w.address, 5)}</Link>
                <Pill tone={w.tier === "ELITE" ? "ok" : w.tier === "WATCH" ? "warn" : "info"}>{w.tier}</Pill>
              </div>
              <div className="v3-card-sub chain-tag"><ChainIcon chain={w.chain} size={14} /> {chainLabel(w.chain)} · {fmtInt(w.metrics.distinct_tokens)} tokens · {fmtInt(w.metrics.cooccurrence_peers ?? 0)} co-occur</div>
              <ul className="v3-breakdown" aria-label={"Score breakdown for " + shortId(w.address, 5)}>
                {BREAKDOWN.map((b) => (
                  <li key={b.key} title={b.label + " " + w.score_breakdown[b.key].toFixed(0)}>
                    <MiniBar value={w.score_breakdown[b.key]} max={30} tone={b.tone} />
                    <span className="v3-breakdown-label">{b.label} <b>{w.score_breakdown[b.key].toFixed(0)}</b></span>
                  </li>
                ))}
              </ul>
              {w.evidence[0] ? <div className="v3-card-foot"><span>{w.evidence[0]}</span></div> : null}
            </li>
          ))}
        </ul>
      ) : null}
      <p className="note muted v3-note">Report generated {fmtTime(report.generated_at)}.</p>
    </section>
  );
}
