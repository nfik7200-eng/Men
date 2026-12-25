import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { ApiError, api } from "../api/client";
import type { ClusterExpand, ClusterFlow, ClusterSummary, ClustersOverview } from "../api/types";
import { RoleHint } from "../auth/RoleHint";
import { useCan } from "../auth/useAuth";
import { DataOriginBanner } from "../components/intel";
import { EmptyState, ErrorState, Loading, Mono, PageHeader, Panel, Pill } from "../components/ui";
import { shortId } from "../lib/format";
import { ClusterGraph } from "../viz/ClusterGraph";
import { EmptyArt, Icon } from "../viz/icons";
import { ProportionBar } from "../viz/charts";
import { useApi } from "../lib/useApi";

type Level = "probable" | "strong";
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


/** Visual summary of the cluster overview: counts, link rules and movement classes as tiles and bars. */
function ClusterSummaryStrip({ data }: { data: ClustersOverview }) {
  const sizes = data.clusters.map((c) => c.size);
  const wallets = sizes.reduce((a, b) => a + b, 0);
  const strong = data.clusters.filter((c) => c.basis === "statistical_signal").length;
  const rules = Object.entries(data.links_by_rule).filter(([, v]) => v > 0);
  const ruleMax = Math.max(1, ...rules.map(([, v]) => v));
  const moves = Object.entries(data.class_totals).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
  const moveTotal = moves.reduce((a, [, v]) => a + v, 0);
  return (
    <div className="cg-strip">
      <div className="kpi-row cg-kpis">
        <div className="kpi" title="Clusters found"><span className="kpi-icon viz-fg-accent"><Icon name="clusters" size={18} /></span><span className="kpi-value">{data.clusters_total}</span><span className="kpi-label">Clusters</span></div>
        <div className="kpi" title="Wallets inside clusters"><span className="kpi-icon viz-fg-info"><Icon name="wallets" size={18} /></span><span className="kpi-value">{wallets}</span><span className="kpi-label">Wallets grouped</span></div>
        <div className="kpi" title="Clusters with at least one strong link"><span className="kpi-icon viz-fg-ok"><Icon name="shield" size={18} /></span><span className="kpi-value">{strong}</span><span className="kpi-label">Statistical signal</span></div>
        <div className="kpi" title="Largest cluster"><span className="kpi-icon viz-fg-violet"><Icon name="graph" size={18} /></span><span className="kpi-value">{sizes.length ? Math.max(...sizes) : 0}</span><span className="kpi-label">Largest cluster</span></div>
        <div className="kpi" title="Exchange-like deposit addresses detected"><span className="kpi-icon viz-fg-warn"><Icon name="deposit" size={18} /></span><span className="kpi-value">{data.deposit_addresses}</span><span className="kpi-label">Deposit addresses</span></div>
      </div>
      <div className="cg-bars">
        <div className="cg-bar-block">
          <span className="cg-bar-title">Links by rule</span>
          <ul className="hbar-list">
            {rules.map(([k, v]) => (
              <li key={k} title={RULE_TEXT[k] ?? k}>
                <span className="hbar-label">{k.replace(/_/g, " ")}</span>
                <span className="hbar-track"><span className={"hbar-fill hbar-w-" + Math.round((v / ruleMax) * 20)} /></span>
                <span className="hbar-value">{v}</span>
              </li>
            ))}
          </ul>
        </div>
        <div className="cg-bar-block">
          <span className="cg-bar-title">Movements · {moveTotal}</span>
          <ProportionBar label="Movements" segments={moves.map(([k, v], i) => ({ key: k, label: CLASS_TEXT[k] ?? k, value: v, tone: (["accent", "info", "violet", "warn", "ok", "bad", "idle"] as const)[i % 7] ?? "idle" }))} />
          <ul className="legend-dots">
            {moves.map(([k, v], i) => (
              <li key={k}><i className={"dot dot-" + ((["accent", "info", "violet", "warn", "ok", "bad", "idle"] as const)[i % 7] ?? "idle")} /> {CLASS_TEXT[k] ?? k} <b>{v}</b></li>
            ))}
          </ul>
        </div>
      </div>
    </div>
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
                <div className="illustrated-empty">
                  <EmptyArt kind="clusters" />
                  <EmptyState title="No clusters yet">Not enough linked wallets in the stored data. Fetch more history around a wallet below.</EmptyState>
                </div>
              ) : (
                <>
                  <ClusterSummaryStrip data={data.data} />
                  <div className="graph-layout cg-layout">
                    <ClusterGraph data={data.data} chain={chain} selected={selected} onSelect={setSelected} />
                    <aside className="graph-details">
                      {selected ? <Detail chain={chain} id={selected} level={level} /> : (
                        <div className="cg-hint">
                          <EmptyArt kind="clusters" />
                          <p className="muted">Select a cluster to see its wallets and the evidence.</p>
                        </div>
                      )}
                    </aside>
                  </div>
                </>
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
