import { useCallback, useMemo, useRef, useState, type PointerEvent, type WheelEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type { ConnectionEdge, ConnectionNode, ConnectionsGraph } from "../api/types";
import { Address } from "../components/Address";
import { EmptyState, ErrorState, Loading, Mono, PageHeader, Panel, Pill } from "../components/ui";
import { humanize } from "../lib/format";
import { useApi } from "../lib/useApi";
import "./connections.css";

type ChainFilter = "all" | "ethereum" | "solana";
export const EDGE_TYPES: { id: string; label: string }[] = [
  { id: "transfer", label: "Transfers" },
  { id: "funding", label: "Funding / source trace" },
  { id: "cluster", label: "Cluster links" },
  { id: "entity", label: "Entity membership (deployments)" },
  { id: "token", label: "Token links" },
  { id: "co_spent", label: "Co-activity" },
];
const NODE_STYLE: Record<string, { color: string; label: string }> = {
  watched: { color: "#f2c14e", label: "Watched wallet" },
  exchange: { color: "#2fbf9f", label: "Exchange" },
  bot: { color: "#e0567a", label: "Bot" },
  contract: { color: "#9b7bea", label: "Contract / program" },
  token: { color: "#d95926", label: "Token" },
  entity: { color: "#5aa9e6", label: "Entity / pool" },
  wallet: { color: "#3987e5", label: "Wallet" },
};
const EDGE_STYLE: Record<string, { color: string; label: string; dash?: string }> = {
  transfer: { color: "#8a94a6", label: "Transfer" },
  funding_source: { color: "#f2c14e", label: "Funding / source trace" },
  cluster: { color: "#c77dff", label: "Cluster link", dash: "6 4" },
  entity_member: { color: "#9b7bea", label: "Entity membership", dash: "2 3" },
  token_interaction: { color: "#d95926", label: "Token interaction", dash: "4 3" },
  co_spent: { color: "#5aa9e6", label: "Co-activity", dash: "1 4" },
};

export function nodeCategory(n: ConnectionNode): string {
  if (n.kind === "wallet" && n.watched) return "watched";
  return NODE_STYLE[n.kind] ? n.kind : "wallet";
}

type Pos = { x: number; y: number };

/** Small deterministic force layout (repulsion + springs + centering); pinned nodes stay put. */
export function forceLayout(
  nodes: { id: string }[],
  edges: { source: string; target: string }[],
  pinned: Map<string, Pos>,
  iterations = 220,
): Map<string, Pos> {
  type P = { id: string; x: number; y: number; dx: number; dy: number; fixed: boolean };
  const pts: P[] = nodes.map((node, i) => {
    const p = pinned.get(node.id);
    const a = i * 2.399963; // golden angle
    const r = 30 + 22 * Math.sqrt(i);
    return { id: node.id, x: p ? p.x : r * Math.cos(a), y: p ? p.y : r * Math.sin(a), dx: 0, dy: 0, fixed: Boolean(p) };
  });
  const index = new Map(pts.map((p, i) => [p.id, i]));
  const links: [number, number][] = [];
  for (const e of edges) {
    const i = index.get(e.source), j = index.get(e.target);
    if (i !== undefined && j !== undefined) links.push([i, j]);
  }
  const n = pts.length;
  const k = Math.sqrt((1100 * 760) / Math.max(1, n)) * 0.55;
  for (let it = 0; it < iterations; it++) {
    const temp = 30 * (1 - it / iterations) + 0.5;
    for (const p of pts) { p.dx = 0; p.dy = 0; }
    for (let i = 0; i < n; i++) {
      const a = pts[i];
      if (!a) continue;
      for (let j = i + 1; j < n; j++) {
        const b = pts[j];
        if (!b) continue;
        let dx = a.x - b.x, dy = a.y - b.y;
        let d2 = dx * dx + dy * dy;
        if (d2 < 0.01) { dx = (i - j) * 0.1 + 0.05; dy = 0.07; d2 = dx * dx + dy * dy; }
        const d = Math.sqrt(d2);
        const f = (k * k) / d;
        a.dx += (dx / d) * f; a.dy += (dy / d) * f;
        b.dx -= (dx / d) * f; b.dy -= (dy / d) * f;
      }
    }
    for (const [i, j] of links) {
      const a = pts[i], b = pts[j];
      if (!a || !b) continue;
      const dx = a.x - b.x, dy = a.y - b.y;
      const d = Math.hypot(dx, dy) || 0.01;
      const f = (d * d) / k;
      a.dx -= (dx / d) * f; a.dy -= (dy / d) * f;
      b.dx += (dx / d) * f; b.dy += (dy / d) * f;
    }
    for (const p of pts) {
      if (p.fixed) continue;
      p.dx -= p.x * 0.08; p.dy -= p.y * 0.08;
      const d = Math.hypot(p.dx, p.dy) || 1;
      const step = Math.min(d, temp);
      p.x += (p.dx / d) * step; p.y += (p.dy / d) * step;
    }
  }
  const pos = new Map<string, Pos>();
  for (const p of pts) pos.set(p.id, { x: p.x, y: p.y });
  return pos;
}

type Sel = { type: "node"; id: string } | { type: "edge"; id: string } | null;

function ForceCanvas({ g, onRecenter }: { g: ConnectionsGraph; onRecenter: (n: ConnectionNode) => void }) {
  const [pinned, setPinned] = useState<Map<string, Pos>>(new Map());
  const base = useMemo(() => forceLayout(g.nodes, g.edges, new Map()), [g]);
  const [dragPos, setDragPos] = useState<Map<string, Pos>>(new Map());
  const pos = useMemo(() => {
    const m = new Map(base);
    for (const [id, p] of pinned) m.set(id, p);
    for (const [id, p] of dragPos) m.set(id, p);
    return m;
  }, [base, pinned, dragPos]);
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const [sel, setSel] = useState<Sel>(g.focus ? { type: "node", id: g.focus.id } : null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const pan = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null);
  const nodeDrag = useRef<{ id: string; moved: boolean } | null>(null);

  const toSvg = (e: { clientX: number; clientY: number }): Pos => {
    const svg = svgRef.current;
    if (!svg) return { x: 0, y: 0 };
    const r = svg.getBoundingClientRect();
    const sx = ((e.clientX - r.left) / Math.max(1, r.width)) * 1100 - 550;
    const sy = ((e.clientY - r.top) / Math.max(1, r.height)) * 760 - 380;
    return { x: sx / view.k - view.x, y: sy / view.k - view.y };
  };
  const zoom = (f: number) => setView((v) => ({ ...v, k: Math.min(5, Math.max(0.2, v.k * f)) }));
  const onWheel = (e: WheelEvent) => zoom(e.deltaY < 0 ? 1.15 : 1 / 1.15);
  const onDown = (e: PointerEvent) => {
    const hit = (e.target as Element).closest("[data-node]") as Element | null;
    if (hit) {
      nodeDrag.current = { id: hit.getAttribute("data-node") ?? "", moved: false };
      (e.currentTarget as Element).setPointerCapture?.(e.pointerId);
      return;
    }
    if ((e.target as Element).closest("[data-edge]")) return;
    pan.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y };
  };
  const onMove = (e: PointerEvent) => {
    const nd = nodeDrag.current;
    if (nd) {
      nd.moved = true;
      const p = toSvg(e);
      setDragPos(new Map([[nd.id, p]]));
      return;
    }
    const d = pan.current;
    if (d) setView((v) => ({ ...v, x: d.vx + (e.clientX - d.x) / v.k, y: d.vy + (e.clientY - d.y) / v.k }));
  };
  const onUp = () => {
    const nd = nodeDrag.current;
    if (nd) {
      const p = dragPos.get(nd.id);
      if (nd.moved && p) setPinned((m) => new Map(m).set(nd.id, p));
      setSel({ type: "node", id: nd.id });
      setDragPos(new Map());
    }
    nodeDrag.current = null;
    pan.current = null;
  };

  const bend = useMemo(() => {
    const groups = new Map<string, string[]>();
    for (const e of g.edges) {
      const key = [e.source, e.target].sort().join("|");
      groups.set(key, [...(groups.get(key) ?? []), e.id]);
    }
    const out = new Map<string, number>();
    for (const list of groups.values()) list.forEach((id, i) => out.set(id, (i - (list.length - 1) / 2) * 26));
    return out;
  }, [g.edges]);

  const selNode = sel?.type === "node" ? g.nodes.find((n) => n.id === sel.id) : undefined;
  const selEdge = sel?.type === "edge" ? g.edges.find((e) => e.id === sel.id) : undefined;
  const incident = selNode ? g.edges.filter((e) => e.source === selNode.id || e.target === selNode.id) : [];
  const neighbours = new Set(incident.flatMap((e) => [e.source, e.target]));
  const byId = useMemo(() => new Map(g.nodes.map((n) => [n.id, n])), [g.nodes]);
  const radius = (n: ConnectionNode) => (n.focus ? 13 : 6 + Math.min(7, Math.sqrt(n.degree) * 1.6));

  return (
    <div className="graph-layout">
      <div className="graph-stage">
        <div className="graph-toolbar">
          <button type="button" className="btn btn-small" onClick={() => zoom(1.25)} aria-label="Zoom in">+</button>
          <button type="button" className="btn btn-small" onClick={() => zoom(0.8)} aria-label="Zoom out">−</button>
          <button type="button" className="btn btn-small" onClick={() => { setView({ x: 0, y: 0, k: 1 }); setPinned(new Map()); }}>Reset view</button>
        </div>
        <svg
          ref={svgRef}
          className="graph-svg conn-svg"
          viewBox="-550 -380 1100 760"
          role="img"
          aria-label={`Connections graph: ${g.nodes.length} nodes, ${g.edges.length} edges`}
          onWheel={onWheel}
          onPointerDown={onDown}
          onPointerMove={onMove}
          onPointerUp={onUp}
          onPointerLeave={onUp}
        >
          <defs>
            {Object.entries(EDGE_STYLE).map(([kind, s]) => (
              <marker key={kind} id={`conn-arrow-${kind}`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" fill={s.color} />
              </marker>
            ))}
          </defs>
          <g transform={`scale(${view.k}) translate(${view.x} ${view.y})`}>
            {g.edges.map((e) => {
              const a = pos.get(e.source), b = pos.get(e.target);
              if (!a || !b) return null;
              const on = sel?.type === "edge" ? sel.id === e.id : selNode ? e.source === selNode.id || e.target === selNode.id : false;
              const dim = selNode ? !(e.source === selNode.id || e.target === selNode.id) : false;
              const off = bend.get(e.id) ?? 0;
              const dx = b.x - a.x, dy = b.y - a.y;
              const len = Math.hypot(dx, dy) || 1;
              const cx = (a.x + b.x) / 2 + (-dy / len) * off;
              const cy = (a.y + b.y) / 2 + (dx / len) * off;
              // stop the line at the target node edge so the arrow head is visible
              const tn = byId.get(e.target);
              const tr = (tn ? radius(tn) : 8) + 3;
              const ex = b.x - (dx / len) * tr, ey = b.y - (dy / len) * tr;
              const st = EDGE_STYLE[e.kind] ?? { color: "#8a94a6", label: e.kind };
              const d = `M ${a.x} ${a.y} Q ${cx} ${cy} ${ex} ${ey}`;
              return (
                <g key={e.id} data-edge="" className="edge-hit" onClick={() => setSel({ type: "edge", id: e.id })}>
                  <path d={d} stroke="transparent" strokeWidth={12} fill="none" />
                  <path d={d} fill="none" stroke={st.color} strokeDasharray={st.dash}
                    strokeWidth={on ? 2.6 : 1 + Math.min(2, Math.log1p(e.weight) / 2)}
                    opacity={dim ? 0.18 : on ? 1 : 0.7}
                    markerEnd={e.directed ? `url(#conn-arrow-${e.kind})` : undefined} />
                  {on && g.edges.length <= 120 ? (
                    <text x={cx} y={cy - 3} className="conn-edge-label">{humanize(e.kind)}{e.tx_count ? ` · ${e.tx_count}×` : ""}</text>
                  ) : null}
                  <title>{`${humanize(e.kind)} · weight ${e.weight}`}</title>
                </g>
              );
            })}
            {g.nodes.map((n) => {
              const p = pos.get(n.id);
              if (!p) return null;
              const cat = nodeCategory(n);
              const st = NODE_STYLE[cat] ?? { color: "#3987e5", label: cat };
              const r = radius(n);
              const dim = selNode ? !neighbours.has(n.id) : false;
              const selected = selNode?.id === n.id;
              return (
                <g key={n.id} data-node={n.id} className="node-hit conn-node" opacity={dim ? 0.3 : 1}
                  role="button" tabIndex={0} aria-label={`${st.label} ${n.address}`}
                  onKeyDown={(ev) => { if (ev.key === "Enter" || ev.key === " ") setSel({ type: "node", id: n.id }); }}>
                  <circle cx={p.x} cy={p.y} r={r + 8} fill="transparent" />
                  {n.kind === "token" ? (
                    <rect x={p.x - r} y={p.y - r} width={r * 2} height={r * 2} transform={`rotate(45 ${p.x} ${p.y})`} fill={st.color} stroke={selected ? "#fff" : "var(--surface)"} strokeWidth={2} />
                  ) : n.kind === "contract" ? (
                    <rect x={p.x - r} y={p.y - r} width={r * 2} height={r * 2} rx={3} fill={st.color} stroke={selected ? "#fff" : "var(--surface)"} strokeWidth={2} />
                  ) : (
                    <circle cx={p.x} cy={p.y} r={r} fill={st.color} stroke={selected ? "#fff" : "var(--surface)"} strokeWidth={selected ? 3 : 2} />
                  )}
                  {n.watched ? <circle cx={p.x} cy={p.y} r={r + 4} fill="none" stroke="#f2c14e" strokeWidth={2} /> : null}
                  {n.focus ? <circle cx={p.x} cy={p.y} r={r + 8} fill="none" stroke="#fff" strokeDasharray="3 3" strokeWidth={1.5} /> : null}
                  {n.focus || n.watched || n.degree >= 4 || selected ? (
                    <text x={p.x + r + 5} y={p.y + 4} className="node-label">{n.short_label}</text>
                  ) : null}
                  <title>{`${st.label} · ${n.chain} · ${n.address}`}</title>
                </g>
              );
            })}
          </g>
        </svg>
        <p className="note">Scroll or use + / − to zoom; drag the background to pan; drag a node to move it; click a node or edge to inspect it.</p>
        <Legend />
      </div>
      <aside className="graph-details" aria-label="Inspector">
        {selNode ? <NodeInspector n={selNode} incident={incident} byId={byId} onSelectEdge={(id) => setSel({ type: "edge", id })} onRecenter={onRecenter} /> : null}
        {selEdge ? <EdgeInspector e={selEdge} byId={byId} onSelectNode={(id) => setSel({ type: "node", id })} /> : null}
        {!sel ? <p className="muted">Click a node or edge to inspect it.</p> : null}
      </aside>
    </div>
  );
}

function Legend() {
  return (
    <div className="conn-legend" aria-label="Legend">
      <div>
        <strong>Nodes</strong>
        {Object.entries(NODE_STYLE).map(([k, s]) => (
          <span key={k}><i style={{ background: s.color, borderRadius: k === "contract" ? 2 : "50%" }} /> {s.label}</span>
        ))}
        <span><i className="conn-ring" /> Watched (gold ring)</span>
      </div>
      <div>
        <strong>Edges</strong>
        {Object.entries(EDGE_STYLE).map(([k, s]) => (
          <span key={k}><b style={{ borderTopColor: s.color, borderTopStyle: s.dash ? "dashed" : "solid" }} /> {s.label}</span>
        ))}
      </div>
    </div>
  );
}

function NodeInspector({ n, incident, byId, onSelectEdge, onRecenter }: {
  n: ConnectionNode; incident: ConnectionEdge[]; byId: Map<string, ConnectionNode>;
  onSelectEdge: (id: string) => void; onRecenter: (n: ConnectionNode) => void;
}) {
  const cat = nodeCategory(n);
  return (
    <>
      <h3>{NODE_STYLE[cat]?.label ?? humanize(n.kind)}{n.focus ? " · focus" : ""}</h3>
      <p><Mono>{n.address}</Mono></p>
      <dl className="kv">
        <dt>Chain</dt><dd>{n.chain}</dd>
        <dt>Kind</dt><dd>{humanize(n.kind)}{n.entity_kind && n.entity_kind !== n.kind ? ` (${n.entity_kind})` : ""}</dd>
        <dt>Watched</dt><dd>{n.watched ? <Pill tone="warn">watched</Pill> : "no"}</dd>
        <dt>Role / category</dt><dd>{n.risk_or_role ? humanize(n.risk_or_role) : "—"}</dd>
        <dt>Labels</dt><dd>{n.labels.length ? n.labels.map(humanize).join(", ") : "—"}</dd>
        <dt>Connected</dt><dd>{n.degree} links shown</dd>
        <dt>Stored transfers</dt><dd>{n.tx_count}</dd>
        <dt>Native volume</dt><dd>{n.volume ? n.volume.toLocaleString(undefined, { maximumFractionDigits: 4 }) : "0"}</dd>
      </dl>
      <div className="conn-actions">
        <button type="button" className="btn btn-small" onClick={() => onRecenter(n)}>Recenter / expand from here</button>
        {n.kind !== "token" ? <Link className="btn btn-small" to={`/wallets/${n.chain}/${encodeURIComponent(n.address)}`}>Open wallet</Link> : null}
      </div>
      <h4>Connections</h4>
      <ul className="metric-list">
        {incident.slice(0, 40).map((e) => {
          const otherId = e.source === n.id ? e.target : e.source;
          const other = byId.get(otherId);
          return (
            <li key={e.id}>
              <button type="button" className="linklike" onClick={() => onSelectEdge(e.id)}>
                {humanize(e.kind)} {e.source === n.id ? "→" : "←"} {other?.short_label ?? otherId}
              </button>
            </li>
          );
        })}
      </ul>
    </>
  );
}

function EdgeInspector({ e, byId, onSelectNode }: { e: ConnectionEdge; byId: Map<string, ConnectionNode>; onSelectNode: (id: string) => void }) {
  const s = byId.get(e.source), t = byId.get(e.target);
  return (
    <>
      <h3>{EDGE_STYLE[e.kind]?.label ?? humanize(e.kind)}</h3>
      <p>
        <button type="button" className="linklike" onClick={() => onSelectNode(e.source)}><Mono>{s?.short_label ?? e.source}</Mono></button>
        {e.directed ? " → " : " ↔ "}
        <button type="button" className="linklike" onClick={() => onSelectNode(e.target)}><Mono>{t?.short_label ?? e.target}</Mono></button>
      </p>
      <dl className="kv">
        <dt>Chain</dt><dd>{e.chain}</dd>
        <dt>Weight</dt><dd>{e.weight}</dd>
        <dt>Transactions</dt><dd>{e.tx_count}</dd>
        {e.total_value ? (<><dt>Total native value</dt><dd>{e.total_value.toLocaleString(undefined, { maximumFractionDigits: 4 })}</dd></>) : null}
        <dt>Evidence records</dt><dd>{e.evidence_count}</dd>
        <dt>Confidence</dt><dd>{e.confidence ?? "—"}</dd>
        <dt>Basis</dt><dd>{e.basis ?? "observed transfers"}</dd>
        {e.assets.length ? (<><dt>Assets</dt><dd className="mono">{e.assets.map((a) => <div key={a}>{a}</div>)}</dd></>) : null}
      </dl>
      {e.notes.length ? <><h4>Evidence summary</h4><ul className="metric-list">{e.notes.map((x) => <li key={x}>{x}</li>)}</ul></> : null}
      <p className="note">A connection is an observed or inferred link. It does not show common ownership or control.</p>
    </>
  );
}

export default function ConnectionsGraphPage() {
  const [params, setParams] = useSearchParams();
  const chain = (params.get("chain") ?? "all") as ChainFilter;
  const address = params.get("address") ?? "";
  const depth = params.get("depth") === "2" ? 2 : 1;
  const limit = Math.min(120, Math.max(10, Number(params.get("limit") ?? "120") || 120));
  const types = (params.get("types") ?? EDGE_TYPES.map((t) => t.id).join(",")).split(",").filter(Boolean);
  const [search, setSearch] = useState(address);

  const update = useCallback((patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) {
      if (v === null || v === "") next.delete(k); else next.set(k, v);
    }
    setParams(next);
  }, [params, setParams]);

  const typesKey = types.join(",");
  const res = useApi(
    () => api.connections({ chain, ...(address ? { address } : {}), depth, limit, edge_types: typesKey }),
    [chain, address, depth, limit, typesKey],
  );

  const submit = () => {
    const v = search.trim();
    if (!v) { update({ address: null, q: null }); return; }
    const looksLikeAddress = /^0x[0-9a-fA-F]{40}$/.test(v) || /^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(v);
    if (looksLikeAddress) update({ address: v });
    else {
      // label search: ask the API, then focus the best match
      api.connections({ chain, q: v, depth, limit, edge_types: typesKey }).then((r) => {
        const m = r.focus;
        if (m) update({ address: m.address, chain: chain === "all" ? m.chain : chain });
        else update({ address: v });
      }).catch(() => update({ address: v }));
    }
  };

  const toggleType = (id: string) => {
    const next = types.includes(id) ? types.filter((t) => t !== id) : [...types, id];
    if (next.length) update({ types: next.length === EDGE_TYPES.length ? null : next.join(",") });
  };

  return (
    <>
      <PageHeader
        title="Connections Graph"
        lede="Interactive map of stored connections: watched wallets, funding and source traces, clusters, transfers, deployments and token activity. Bounded and read-only."
      />
      <Panel title="Controls">
        <form className="conn-controls" onSubmit={(e) => { e.preventDefault(); submit(); }} role="search">
          <label className="field">
            <span>Wallet address or label</span>
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="0x… / Solana address / exchange" aria-label="Wallet address or label" />
          </label>
          <button type="submit" className="btn">Focus</button>
          {address ? <button type="button" className="btn" onClick={() => { setSearch(""); update({ address: null }); }}>Show overview</button> : null}
          <label className="field">
            <span>Chain</span>
            <select value={chain} onChange={(e) => update({ chain: e.target.value === "all" ? null : e.target.value })} aria-label="Chain">
              <option value="all">All</option>
              <option value="ethereum">ETH</option>
              <option value="solana">SOL</option>
            </select>
          </label>
          <label className="field">
            <span>Depth</span>
            <select value={depth} onChange={(e) => update({ depth: e.target.value === "2" ? "2" : null })} aria-label="Depth">
              <option value={1}>1-hop</option>
              <option value={2}>2-hop</option>
            </select>
          </label>
          <label className="field">
            <span>Max nodes: {limit}</span>
            <input type="range" min={10} max={120} step={5} value={limit} onChange={(e) => update({ limit: e.target.value === "120" ? null : e.target.value })} aria-label="Max nodes" />
          </label>
        </form>
        <fieldset className="status-filter conn-types">
          <legend>Edge types</legend>
          {EDGE_TYPES.map((t) => (
            <label key={t.id} className="check">
              <input type="checkbox" checked={types.includes(t.id)} onChange={() => toggleType(t.id)} /> {t.label}
            </label>
          ))}
        </fieldset>
      </Panel>
      {res.status === "loading" ? <Loading label="Building connections from stored data…" /> : null}
      {res.status === "error" ? <ErrorState error={res.error} onRetry={res.reload} /> : null}
      {res.status === "ready" ? (
        <Panel
          title={`${res.data.counts.nodes} nodes · ${res.data.counts.edges} edges${res.data.focus ? ` · focus ${res.data.focus.address.slice(0, 10)}…` : " · watched-network overview"}`}
          aside={<span className="muted">{res.data.elapsed_ms} ms</span>}
        >
          <p className="note">{res.data.statement}</p>
          {res.data.mode === "unresolved" ? <p><Pill tone="warn">not found</Pill> No stored wallet, entity or label matches that search.</p> : null}
          {res.data.truncation.nodes_truncated || res.data.truncation.edges_truncated ? (
            <p><Pill tone="warn">bounded</Pill> Showing the strongest links within the node/edge limits.</p>
          ) : null}
          {res.data.edges.length === 0 ? (
            <EmptyState title="No connections to show">Nothing stored links this selection yet.</EmptyState>
          ) : (
            <ForceCanvas
              key={`${chain}:${address}:${depth}:${limit}:${typesKey}`}
              g={res.data}
              onRecenter={(n) => { setSearch(n.address); update({ address: n.address, chain: chain === "all" ? null : n.chain }); }}
            />
          )}
          {address ? <p className="note">Focused on <Address value={address} />.</p> : null}
        </Panel>
      ) : null}
    </>
  );
}
