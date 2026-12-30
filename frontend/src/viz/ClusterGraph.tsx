import { useMemo, useRef, useState, type PointerEvent, type WheelEvent } from "react";
import type { ClusterFlow, ClusterSummary, ClustersOverview } from "../api/types";
import { shortId } from "../lib/format";
import { forceLayout } from "../pages/ConnectionsGraph";

type Pos = { x: number; y: number };
type GNode = {
  id: string;
  kind: "cluster" | "external";
  size: number;
  basis?: ClusterSummary["basis"];
  rules?: Record<string, number>;
  degree: number;
  flowCount: number;
};
type GEdge = { id: string; source: string; target: string; count: number; amount: string | null; classes: Record<string, number>; intra: boolean };

export const CLUSTER_COLORS = { statistical_signal: "#4f9cf0", hypothesis: "#a99cf5", external: "#8fa3b8" } as const;

const W = 1100, H = 700;

/** Build graph nodes/edges from the clusters overview: clusters, external counterparties, and money flows. */
export function buildClusterGraph(data: ClustersOverview, showExternal: boolean, maxExternal = 40) {
  const ids = new Set(data.clusters.map((c) => c.id));
  const extWeight = new Map<string, number>();
  for (const f of data.flows) {
    for (const [id, isCluster] of [[f.source, f.source_is_cluster], [f.target, f.target_is_cluster]] as const) {
      if (!ids.has(id) && !isCluster) extWeight.set(id, (extWeight.get(id) ?? 0) + f.count);
    }
  }
  const externals = showExternal
    ? [...extWeight.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, maxExternal)
    : [];
  const extIds = new Set(externals.map(([id]) => id));
  const nodes: GNode[] = data.clusters.map((c) => ({
    id: c.id, kind: "cluster", size: c.size, basis: c.basis, rules: c.rules, degree: 0, flowCount: 0,
  }));
  for (const [id] of externals) nodes.push({ id, kind: "external", size: 1, degree: 0, flowCount: 0 });
  const known = new Set(nodes.map((n) => n.id));
  const edges: GEdge[] = [];
  const intra = new Map<string, number>();
  data.flows.forEach((f: ClusterFlow, i) => {
    if (f.intra_cluster) {
      intra.set(f.source, (intra.get(f.source) ?? 0) + f.count);
      return;
    }
    if (!known.has(f.source) || !known.has(f.target)) return;
    edges.push({ id: "e" + i, source: f.source, target: f.target, count: f.count, amount: f.amount, classes: f.classes, intra: false });
  });
  const byId = new Map(nodes.map((n) => [n.id, n]));
  for (const e of edges) {
    const a = byId.get(e.source), b = byId.get(e.target);
    if (a) { a.degree++; a.flowCount += e.count; }
    if (b) { b.degree++; b.flowCount += e.count; }
  }
  for (const n of nodes) n.flowCount += intra.get(n.id) ?? 0;
  return { nodes, edges, intra, externalsHidden: showExternal ? Math.max(0, extWeight.size - extIds.size) : extWeight.size, externalsTotal: extWeight.size };
}


/**
 * Layout: clusters are placed by a force layout on cluster-to-cluster flows only, then pushed apart so
 * bubbles never overlap. Counterparties sit on a ring around the cluster area, next to the clusters they
 * transact with, so leaf nodes do not collapse into the centre or fly off.
 */
export function layoutClusterGraph(nodes: GNode[], edges: GEdge[]): Map<string, Pos> {
  const clusters = nodes.filter((n) => n.kind === "cluster");
  const externals = nodes.filter((n) => n.kind === "external");
  const cids = new Set(clusters.map((n) => n.id));
  const cc = edges.filter((e) => cids.has(e.source) && cids.has(e.target));
  const pos = forceLayout(clusters, cc, new Map(), 300);
  // normalise: centre on centroid
  let cx = 0, cy = 0;
  for (const c of clusters) { const p = pos.get(c.id); if (p) { cx += p.x; cy += p.y; } }
  if (clusters.length) { cx /= clusters.length; cy /= clusters.length; }
  for (const c of clusters) { const p = pos.get(c.id); if (p) { p.x -= cx; p.y -= cy; } }
  // normalise scale: the force layout spreads disconnected clusters widely, so fit them into a fixed area first
  let ext0 = 1;
  for (const c of clusters) { const p = pos.get(c.id); if (p) ext0 = Math.max(ext0, Math.hypot(p.x, p.y)); }
  const target = 40 + 34 * Math.sqrt(Math.max(1, clusters.length));
  const f0 = target / ext0;
  for (const c of clusters) { const p = pos.get(c.id); if (p) { p.x *= f0; p.y *= f0; } }
  // scale so the average nearest-neighbour spacing fits the bubbles
  const sep = (a: GNode, b: GNode) => clusterRadius(a) + clusterRadius(b) + 26;
  for (let it = 0; it < 120; it++) {
    let moved = false;
    for (let i = 0; i < clusters.length; i++) {
      for (let j = i + 1; j < clusters.length; j++) {
        const a = clusters[i], b = clusters[j];
        if (!a || !b) continue;
        const pa = pos.get(a.id), pb = pos.get(b.id);
        if (!pa || !pb) continue;
        let dx = pb.x - pa.x, dy = pb.y - pa.y;
        let d = Math.hypot(dx, dy);
        const need = sep(a, b);
        if (d < need) {
          if (d < 0.01) { dx = (i - j) * 0.1 + 0.3; dy = 0.2; d = Math.hypot(dx, dy); }
          const push = (need - d) / 2;
          pa.x -= (dx / d) * push; pa.y -= (dy / d) * push;
          pb.x += (dx / d) * push; pb.y += (dy / d) * push;
          moved = true;
        }
      }
    }
    if (!moved) break;
  }
  let R = 60;
  for (const c of clusters) { const p = pos.get(c.id); if (p) R = Math.max(R, Math.hypot(p.x, p.y) + clusterRadius(c)); }
  // counterparties on an outer ring, ordered by the angle of their linked clusters' centroid
  const angleOf = new Map<string, number>();
  for (const x of externals) {
    let sx = 0, sy = 0, n = 0;
    for (const e of edges) {
      const other = e.source === x.id ? e.target : e.target === x.id ? e.source : null;
      if (other && cids.has(other)) { const p = pos.get(other); if (p) { sx += p.x; sy += p.y; n++; } }
    }
    angleOf.set(x.id, n ? Math.atan2(sy, sx) : 0);
  }
  const ordered = [...externals].sort((a, b) => (angleOf.get(a.id) ?? 0) - (angleOf.get(b.id) ?? 0));
  const ring = R + 70;
  ordered.forEach((x, i) => {
    const a = ordered.length > 1 ? (i / ordered.length) * Math.PI * 2 - Math.PI / 2 : 0;
    const rr = ring + (i % 2) * 22;
    pos.set(x.id, { x: rr * Math.cos(a), y: rr * Math.sin(a) });
  });
  return pos;
}

export function clusterRadius(n: GNode): number {
  return n.kind === "cluster" ? 9 + 4.2 * Math.sqrt(n.size) : 5;
}

function rulesText(rules: Record<string, number> | undefined): string {
  if (!rules) return "";
  return Object.entries(rules).map(([k, v]) => v + " " + k.replace(/_/g, " ")).join(", ");
}

export function ClusterGraph({ data, chain, selected, onSelect, compact = false }: {
  data: ClustersOverview;
  chain: string;
  selected: string | null;
  onSelect: (id: string | null) => void;
  compact?: boolean;
}) {
  const [showExternal, setShowExternal] = useState(!compact);
  const [showLabels, setShowLabels] = useState(false);
  const g = useMemo(() => buildClusterGraph(data, showExternal), [data, showExternal]);
  const pos = useMemo(() => layoutClusterGraph(g.nodes, g.edges), [g]);
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const [hover, setHover] = useState<{ id: string; x: number; y: number } | null>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const pan = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null);

  // Fit the layout into the viewBox once per graph.
  const fit = useMemo(() => {
    let maxX = 1, maxY = 1;
    for (const p of pos.values()) { maxX = Math.max(maxX, Math.abs(p.x)); maxY = Math.max(maxY, Math.abs(p.y)); }
    return Math.min(2.6, Math.min((W / 2 - 40) / (maxX + 20), (H / 2 - 30) / (maxY + 20)));
  }, [pos]);

  const zoom = (f: number) => setView((v) => ({ ...v, k: Math.min(6, Math.max(0.25, v.k * f)) }));
  const onWheel = (e: WheelEvent) => zoom(e.deltaY < 0 ? 1.15 : 1 / 1.15);
  const onDown = (e: PointerEvent) => {
    if ((e.target as Element).closest("[data-cnode]")) return;
    pan.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y };
  };
  const onMove = (e: PointerEvent) => {
    const d = pan.current;
    if (!d) return;
    const svg = svgRef.current;
    const scale = svg ? W / Math.max(1, svg.getBoundingClientRect().width) : 1;
    setView((v) => ({ ...v, x: d.vx + ((e.clientX - d.x) * scale) / (v.k * fit), y: d.vy + ((e.clientY - d.y) * scale) / (v.k * fit) }));
  };
  const onUp = () => { pan.current = null; };

  const byId = useMemo(() => new Map(g.nodes.map((n) => [n.id, n])), [g.nodes]);
  const neighbours = useMemo(() => {
    const s = new Set<string>();
    if (!selected) return s;
    s.add(selected);
    for (const e of g.edges) {
      if (e.source === selected) s.add(e.target);
      if (e.target === selected) s.add(e.source);
    }
    return s;
  }, [g.edges, selected]);

  const hoverNode = hover ? byId.get(hover.id) : undefined;

  return (
    <div className={"cluster-graph" + (compact ? " cluster-graph-compact" : "")}>
      {!compact ? (
        <div className="graph-toolbar cg-toolbar">
          <button type="button" className="btn btn-small" onClick={() => zoom(1.25)} aria-label="Zoom in">+</button>
          <button type="button" className="btn btn-small" onClick={() => zoom(0.8)} aria-label="Zoom out">−</button>
          <button type="button" className="btn btn-small" onClick={() => setView({ x: 0, y: 0, k: 1 })}>Reset view</button>
          <label className="check"><input type="checkbox" checked={showExternal} onChange={(e) => setShowExternal(e.target.checked)} /> Counterparties</label>
          <label className="check"><input type="checkbox" checked={showLabels} onChange={(e) => setShowLabels(e.target.checked)} /> Labels</label>
        </div>
      ) : null}
      <div className="cg-stage">
        <svg
          ref={svgRef}
          className="graph-svg cg-svg"
          viewBox={-W / 2 + " " + -H / 2 + " " + W + " " + H}
          role="group"
          aria-label={"Cluster graph: " + data.clusters.length + " clusters, " + g.edges.length + " money-flow links"}
          onWheel={compact ? undefined : onWheel}
          onPointerDown={compact ? undefined : onDown}
          onPointerMove={compact ? undefined : onMove}
          onPointerUp={onUp}
          onPointerLeave={() => { onUp(); setHover(null); }}
        >
          <defs>
            <marker id="cg-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" className="cg-arrow" />
            </marker>
            <radialGradient id="cg-glow">
              <stop offset="60%" stopColor="#4f9cf0" stopOpacity="0.0" />
              <stop offset="100%" stopColor="#4f9cf0" stopOpacity="0.0" />
            </radialGradient>
          </defs>
          <g transform={"scale(" + view.k * fit + ") translate(" + view.x + " " + view.y + ")"}>
            {g.edges.map((e) => {
              const a = pos.get(e.source), b = pos.get(e.target);
              if (!a || !b) return null;
              const on = selected ? e.source === selected || e.target === selected : false;
              const dim = selected ? !on : false;
              const dx = b.x - a.x, dy = b.y - a.y;
              const len = Math.hypot(dx, dy) || 1;
              const cx = (a.x + b.x) / 2 + (-dy / len) * len * 0.12;
              const cy = (a.y + b.y) / 2 + (dx / len) * len * 0.12;
              const tn = byId.get(e.target);
              const tr = (tn ? clusterRadius(tn) : 6) + 4;
              // end the curve short of the target node, approximated along the straight line
              const ex = b.x - (dx / len) * tr, ey = b.y - (dy / len) * tr;
              return (
                <g key={e.id} className="cg-edge">
                  <path d={"M " + a.x + " " + a.y + " Q " + cx + " " + cy + " " + ex + " " + ey} fill="none"
                    strokeWidth={0.8 + Math.min(4, Math.log2(1 + e.count))}
                    opacity={dim ? 0.12 : on ? 0.95 : 0.5}
                    markerEnd="url(#cg-arrow)" className={on ? "cg-edge-on" : ""}>
                    <title>{shortId(e.source) + " → " + shortId(e.target) + ": " + e.count + " transfer(s)" + (e.amount ? ", " + e.amount : "")}</title>
                  </path>
                </g>
              );
            })}
            {g.nodes.map((n) => {
              const p = pos.get(n.id);
              if (!p) return null;
              const r = clusterRadius(n);
              const isSel = selected === n.id;
              const dim = selected ? !neighbours.has(n.id) : false;
              const fill = n.kind === "external" ? CLUSTER_COLORS.external : n.basis === "statistical_signal" ? CLUSTER_COLORS.statistical_signal : CLUSTER_COLORS.hypothesis;
              const loop = g.intra.get(n.id) ?? 0;
              const label = n.kind === "cluster" ? "Cluster of " + n.size + " wallets" : "Counterparty " + n.id;
              return (
                <g key={n.id} data-cnode={n.id} transform={"translate(" + p.x + " " + p.y + ")"} opacity={dim ? 0.25 : 1}
                  className={"cg-node cg-node-" + n.kind + (isSel ? " cg-node-sel" : "")}
                  role={n.kind === "cluster" && !compact ? "button" : undefined}
                  tabIndex={n.kind === "cluster" && !compact ? 0 : undefined}
                  aria-label={n.kind === "cluster" && !compact ? label : undefined}
                  aria-pressed={n.kind === "cluster" && !compact ? isSel : undefined}
                  onClick={() => { if (n.kind === "cluster" && !compact) onSelect(isSel ? null : n.id); }}
                  onKeyDown={(ev) => { if (n.kind === "cluster" && !compact && (ev.key === "Enter" || ev.key === " ")) { ev.preventDefault(); onSelect(isSel ? null : n.id); } }}
                  onPointerEnter={() => setHover({ id: n.id, x: p.x, y: p.y })}
                  onFocus={() => setHover({ id: n.id, x: p.x, y: p.y })}
                  onBlur={() => setHover(null)}
                >
                  <circle r={r + 7} fill="transparent" />
                  {n.kind === "cluster" ? <circle r={r + 5} fill={fill} opacity={0.14} /> : null}
                  {loop > 0 && n.kind === "cluster" ? <circle r={r + 3} fill="none" stroke={fill} strokeOpacity={0.55} strokeDasharray="2 3" strokeWidth={1.2} /> : null}
                  {n.kind === "external" ? (
                    <rect x={-r} y={-r} width={r * 2} height={r * 2} transform="rotate(45)" fill={fill} stroke="var(--bg)" strokeWidth={1.2} />
                  ) : (
                    <circle r={r} fill={fill} fillOpacity={isSel ? 0.95 : 0.72} stroke={isSel ? "#ffffff" : fill} strokeWidth={isSel ? 2.5 : 1.5} />
                  )}
                  {n.kind === "cluster" && r >= 13 ? (
                    <text y={4} textAnchor="middle" className="cg-size">{n.size}</text>
                  ) : null}
                  {(showLabels || hover?.id === n.id || isSel) && n.kind === "cluster" && !compact ? (
                    <text y={r + 15} textAnchor="middle" className="cg-label">{n.id.slice(-6)}</text>
                  ) : null}
                  <title>{label + (n.kind === "cluster" ? " · " + (n.basis === "statistical_signal" ? "statistical signal" : "hypothesis") : "")}</title>
                </g>
              );
            })}
          </g>
        </svg>
        {hoverNode && hover && !compact ? (
          <div className="cg-tip" aria-hidden="true"
          >
            <TipBody n={hoverNode} intra={g.intra.get(hoverNode.id) ?? 0} chain={chain} />
          </div>
        ) : null}
      </div>
      <div className="cg-legend" aria-label="Cluster graph legend">
        <span><i className="cg-sw cg-sw-signal" /> Statistical signal</span>
        <span><i className="cg-sw cg-sw-hypo" /> Hypothesis</span>
        {showExternal ? <span><i className="cg-sw cg-sw-ext" /> Counterparty</span> : null}
        <span><i className="cg-sw-line" /> Money flow (arrow = direction)</span>
        <span><i className="cg-sw cg-sw-loop" /> Internal moves</span>
        <span className="muted">Node size = wallets{g.externalsHidden > 0 && showExternal ? " · " + g.externalsHidden + " smaller counterparties hidden" : ""}</span>
      </div>
      {!compact ? <p className="note">Scroll to zoom, drag the background to pan, hover for details, click a cluster to open its members and evidence.</p> : null}
    </div>
  );
}

function TipBody({ n, intra, chain }: { n: GNode; intra: number; chain: string }) {
  if (n.kind === "external")
    return (
      <>
        <strong>Counterparty</strong>
        <span className="mono">{shortId(n.id)}</span>
        <span className="muted">{n.degree} link(s) · {n.flowCount} transfer(s)</span>
      </>
    );
  return (
    <>
      <strong>Cluster {n.id.slice(-6)}</strong>
      <span>{n.size} wallets · {n.basis === "statistical_signal" ? "statistical signal" : "hypothesis"}</span>
      {n.rules && Object.keys(n.rules).length ? <span className="muted">{rulesText(n.rules)}</span> : null}
      <span className="muted">{n.degree} flow link(s) · {intra} internal move(s) · {chain}</span>
    </>
  );
}

