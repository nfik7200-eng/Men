import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { ApiError, api } from "../api/client";
import type { ClusterExpand, ClusterFlow, ClusterSummary, ClustersOverview } from "../api/types";
import { RoleHint } from "../auth/RoleHint";
import { useCan } from "../auth/useAuth";
import { DataOriginBanner } from "../components/intel";
import { EmptyState, ErrorState, Loading, Mono, PageHeader, Panel, Pill } from "../components/ui";
import { shortId } from "../lib/format";
import { useApi } from "../lib/useApi";

type Level = "probable" | "strong";
const STRONG = "#3987e5";
const HYPO = "#9c8cf0";
const FLOW = "#8a94a6";
const RULE_TEXT: Record<string, string> = {
  deposit_reuse: "paid the same exchange-like deposit address",
  shared_funder: "first funded by the same wallet",
  common_sweep: "swept funds to the same collector",
  mutual_transfers: "sent each other funds repeatedly",
};
const CLASS_TEXT: Record<string, string> = {
  cex_deposit: "exchange-like deposits",
  internal_move: "internal moves",
  swap_buy: "buys",
  swap_sell: "sells",
  transfer: "transfers",
  mint: "mints",
  burn: "burns",
  unknown: "unknown",
};

export type Bubble = { id: string; x: number; y: number; r: number };

/** Deterministic layout: biggest cluster in the centre, the rest on a golden-angle spiral. */
export function layoutBubbles(clusters: ClusterSummary[], width: number, height: number): Bubble[] {
  const sorted = [...clusters].sort((a, b) => b.size - a.size || a.id.localeCompare(b.id));
  const golden = Math.PI * (3 - Math.sqrt(5));
  return sorted.map((c, i) => {
    const r = 12 + 7 * Math.sqrt(c.size);
    const dist = i === 0 ? 0 : 46 * Math.sqrt(i) + r;
    return { id: c.id, x: width / 2 + dist * Math.cos(i * golden), y: height / 2 + dist * Math.sin(i * golden), r };
  });
}

function ClusterMap({ data, selected, onSelect }: { data: ClustersOverview; selected: string | null; onSelect: (id: string) => void }) {
  const W = 720, H = 460;
  const bubbles = layoutBubbles(data.clusters, W, H);
  const at = new Map(bubbles.map((b) => [b.id, b]));
  const between = data.flows.filter((f) => f.source_is_cluster && f.target_is_cluster && !f.intra_cluster);
  return (
    <figure className="chart">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${data.clusters.length} wallet clusters`} style={{ width: "100%", maxHeight: 480 }}>
        {between.map((f, i) => {
          const a = at.get(f.source), b = at.get(f.target);
          if (!a || !b) return null;
          return (
            <line key={`f${i}`} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={FLOW} strokeOpacity={0.6} strokeWidth={1 + Math.log2(1 + f.count)}>
              <title>{`${f.count} transfer(s)${f.amount ? `, ${f.amount}` : ""}`}</title>
            </line>
          );
        })}
        {data.clusters.map((c) => {
          const b = at.get(c.id);
          if (!b) return null;
          const isSel = c.id === selected;
          return (
            <g key={c.id} role="button" tabIndex={0} aria-label={`Cluster of ${c.size} wallets`} onClick={() => onSelect(c.id)}
              onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") onSelect(c.id); }} style={{ cursor: "pointer" }}>
              <circle cx={b.x} cy={b.y} r={b.r} fill={c.basis === "statistical_signal" ? STRONG : HYPO} fillOpacity={isSel ? 0.9 : 0.55}
                stroke={isSel ? "currentColor" : "none"} strokeWidth={2} />
              <text x={b.x} y={b.y + 4} textAnchor="middle" fontSize={12} fill="currentColor">{c.size}</text>
            </g>
          );
        })}
      </svg>
      <figcaption className="muted">
        Bubble size = wallets in the cluster. <span style={{ color: STRONG }}>●</span> has a strong link (statistical signal),{" "}
        <span style={{ color: HYPO }}>●</span> medium links only (hypothesis). Lines = transfers between clusters.
      </figcaption>
    </figure>
  );
}

function flowLabel(f: ClusterFlow, chain: string) {
  const asset = f.asset ? shortId(f.asset) : chain === "solana" ? "SOL" : "ETH";
  return `${f.count}× ${f.amount ?? "?"} ${asset}`;
}

function Detail({ chain, id, level }: { chain: string; id: string; level: Level }) {
  const d = useApi(() => api.clusterDetail(chain, id, level), [chain, id, level]);
  if (d.status === "loading") return <Loading />;
  if (d.status === "error") return <ErrorState error={d.error} onRetry={d.reload} />;
  const c = d.data;
  return (
    <section className="stack" aria-label="Cluster detail">
      <p>
        <strong>{c.members.length} wallets</strong>{" "}
        <Pill tone={c.basis === "statistical_signal" ? "ok" : "warn"}>{c.basis === "statistical_signal" ? "statistical signal" : "hypothesis"}</Pill>
      </p>
      <h3>Members</h3>
      <ul className="plain">
        {c.members.map((m) => (
          <li key={m.address}>
            <Link to={`/wallets?chain=${chain}&address=${m.address}`}><Mono title={m.address}>{shortId(m.address)}</Mono></Link>{" "}
            <span className="muted">{m.account_type ?? "type unknown"} · {m.counterparties} counterparties{m.ingested ? " · history ingested" : ""}</span>
          </li>
        ))}
      </ul>
      <h3>Why they are grouped</h3>
      <ul className="plain">
        {c.links.map((l, i) => (
          <li key={i}>
            <Mono title={l.a}>{shortId(l.a)}</Mono> and <Mono title={l.b}>{shortId(l.b)}</Mono> {RULE_TEXT[l.rule] ?? l.rule}{" "}
            <Pill tone={l.strength === "strong" ? "ok" : "idle"}>{l.strength}</Pill>
            <div className="muted mono wrap-any">evidence: {l.evidence.slice(0, 4).map(shortId).join(", ")}{l.evidence.length > 4 ? ` +${l.evidence.length - 4}` : ""}</div>
          </li>
        ))}
      </ul>
      {c.flows.length ? (
        <>
          <h3>Money in and out</h3>
          <ul className="plain">
            {c.flows.slice(0, 20).map((f, i) => (
              <li key={i}>
                {f.intra_cluster ? "inside the cluster" : f.source === id ? <>to <Mono title={f.target}>{shortId(f.target)}</Mono></> : <>from <Mono title={f.source}>{shortId(f.source)}</Mono></>}
                {": "}{flowLabel(f, chain)} <span className="muted">({Object.entries(f.classes).map(([k, v]) => `${v} ${CLASS_TEXT[k] ?? k}`).join(", ")})</span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </section>
  );
}

function ExpandForm({ chain, onDone }: { chain: string; onDone: () => void }) {
  const can = useCan("POST", "/clusters/ethereum/expand");
  const [address, setAddress] = useState("");
  const [limit, setLimit] = useState(5);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ClusterExpand | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    try {
      setResult(await api.expandCluster(chain, address.trim(), limit));
      onDone();
    } catch (err) {
      setMsg(err instanceof ApiError ? err.message : "The expansion could not run.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Panel title="Grow the data around a wallet" aside={<RoleHint can={can} />}>
      <p className="muted">
        Clusters can only use transfers BIP has stored. This fetches a wallet&apos;s history, then up to {limit} of its counterparties, through your
        free providers (each run is capped). Exchanges and other busy addresses are skipped.
      </p>
      <form className="stack" onSubmit={(e) => void submit(e)}>
        <label>Wallet address <input type="text" className="mono" spellCheck={false} value={address} onChange={(e) => setAddress(e.target.value)} placeholder="0x… or Solana address" /></label>
        <label>Counterparties to fetch <input type="number" min={0} max={10} value={limit} onChange={(e) => setLimit(Number(e.target.value))} /></label>
        <div>
          <button type="submit" className="btn" disabled={!can.allowed || busy || !address.trim()} title={can.reason}>{busy ? "Fetching… (can take a minute)" : "Fetch and recluster"}</button>
        </div>
      </form>
      {msg ? <p role="alert">{msg}</p> : null}
      {result ? (
        <p role="status">
          Fetched {result.runs.length} wallet(s) using {result.rpc_calls} request(s):{" "}
          {result.runs.map((r) => `${shortId(r.address)} ${r.status ?? "?"}`).join(", ")}.
        </p>
      ) : null}
    </Panel>
  );
}

export default function Clusters() {
  const [chain, setChain] = useState("ethereum");
  const [level, setLevel] = useState<Level>("probable");
  const [selected, setSelected] = useState<string | null>(null);
  const data = useApi(() => api.clusters(chain, level), [chain, level]);
  return (
    <>
      <PageHeader title="Wallet clusters" lede="Wallets that on-chain evidence suggests are controlled together, and how money moves between them." />
      <div className="stack">
        <Panel
          title="Cluster map"
          aside={
            <span>
              <label>Chain <select value={chain} onChange={(e) => { setChain(e.target.value); setSelected(null); }}>
                <option value="ethereum">Ethereum</option><option value="solana">Solana</option>
              </select></label>{" "}
              <label>Links <select value={level} onChange={(e) => { setLevel(e.target.value as Level); setSelected(null); }}>
                <option value="probable">strong + medium</option><option value="strong">strong only</option>
              </select></label>
            </span>
          }
        >
          {data.status === "loading" ? <Loading /> : null}
          {data.status === "error" ? <ErrorState error={data.error} onRetry={data.reload} /> : null}
          {data.status === "ready" ? (
            <>
              <DataOriginBanner origin={data.data.data_origin} />
              <p className="muted">{data.data.statement}</p>
              <p>
                {data.data.clusters_total} cluster(s) from {data.data.coverage.transfers_scanned} stored transfer(s)
                {data.data.coverage.truncated ? " (newest rows only: row limit reached)" : ""}; {data.data.deposit_addresses} exchange-like deposit
                address(es) detected. Movements:{" "}
                {Object.entries(data.data.class_totals).filter(([, v]) => v > 0).map(([k, v]) => `${v} ${CLASS_TEXT[k] ?? k}`).join(", ") || "none"}.
              </p>
              {data.data.clusters.length === 0 ? (
                <EmptyState title="No clusters yet">Not enough linked wallets in the stored data. Fetch more history around a wallet below.</EmptyState>
              ) : (
                <div className="graph-layout">
                  <ClusterMap data={data.data} selected={selected} onSelect={setSelected} />
                  <aside className="graph-details">
                    {selected ? <Detail chain={chain} id={selected} level={level} /> : <p className="muted">Select a bubble to see its wallets and the evidence.</p>}
                  </aside>
                </div>
              )}
              {data.data.refused_merges.length ? (
                <p role="note" className="muted">
                  {data.data.refused_merges.length} merge(s) refused because the group would have grown too large; one side may be an unlabelled
                  exchange or service.
                </p>
              ) : null}
              <details>
                <summary>Limitations</summary>
                <ul>{data.data.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
              </details>
            </>
          ) : null}
        </Panel>
        <ExpandForm chain={chain} onDone={data.reload} />
      </div>
    </>
  );
}
