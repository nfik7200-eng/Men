import type { ReactNode } from "react";

/** Inline SVG icon set for the visual redesign. Decorative by default (aria-hidden). */
const PATHS: Record<string, ReactNode> = {
  overview: <><rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></>,
  alerts: <><path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z" /><path d="M10 20a2 2 0 0 0 4 0" /></>,
  chains: <><path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1" /><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1" /></>,
  providers: <><rect x="3" y="4" width="18" height="6" rx="1.5" /><rect x="3" y="14" width="18" height="6" rx="1.5" /><path d="M7 7h.01M7 17h.01" /></>,
  coverage: <><circle cx="12" cy="12" r="8.5" /><path d="M12 3.5A8.5 8.5 0 0 1 20.5 12H12z" /></>,
  wallets: <><rect x="3" y="6" width="18" height="13" rx="2" /><path d="M3 9h18" /><circle cx="16.5" cy="13.5" r="1.2" /></>,
  flows: <><path d="M4 8h14l-3-3M20 16H6l3 3" /></>,
  graph: <><circle cx="6" cy="6" r="2.5" /><circle cx="18" cy="7" r="2.5" /><circle cx="12" cy="18" r="2.5" /><path d="M8.3 7.2 15.6 7M7.2 8.2l3.6 7.6M16.8 9.2l-3.6 6.6" /></>,
  connections: <><circle cx="12" cy="12" r="2.5" /><circle cx="4.5" cy="6" r="2" /><circle cx="19.5" cy="6" r="2" /><circle cx="12" cy="20" r="2" /><path d="M6.3 7.2 10 10.5M17.7 7.2 14 10.5M12 14.5V18" /></>,
  clusters: <><circle cx="8" cy="9" r="4.5" /><circle cx="16" cy="9" r="4.5" /><circle cx="12" cy="16" r="4.5" /></>,
  explorer: <><circle cx="12" cy="12" r="8.5" /><path d="M12 7v5l3.5 2" /></>,
  signals: <><path d="M3 12h4l2.5-6 4 12 2.5-6h5" /></>,
  research: <><path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.8 3h10.4A2 2 0 0 0 19 18l-5-9V3" /><path d="M7.5 15h9" /></>,
  opportunities: <><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1" /><circle cx="12" cy="12" r="3" /></>,
  attribution: <><path d="M3 12 12 3h8v8l-9 9z" /><circle cx="16" cy="8" r="1.5" /></>,
  strategies: <><circle cx="12" cy="12" r="8.5" /><circle cx="12" cy="12" r="4.5" /><circle cx="12" cy="12" r="1" /></>,
  classification: <><path d="M12 3 3 8l9 5 9-5z" /><path d="m3 12 9 5 9-5M3 16l9 5 9-5" /></>,
  investigations: <><circle cx="10.5" cy="10.5" r="6.5" /><path d="m20 20-4.8-4.8" /></>,
  cases: <><rect x="3" y="7" width="18" height="13" rx="2" /><path d="M9 7V5a1.5 1.5 0 0 1 1.5-1.5h3A1.5 1.5 0 0 1 15 5v2" /></>,
  watchlists: <><path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z" /><circle cx="12" cy="12" r="3" /></>,
  sources: <><ellipse cx="12" cy="5.5" rx="8" ry="2.8" /><path d="M4 5.5v13c0 1.5 3.6 2.8 8 2.8s8-1.3 8-2.8v-13M4 12c0 1.5 3.6 2.8 8 2.8s8-1.3 8-2.8" /></>,
  web: <><circle cx="12" cy="12" r="8.5" /><path d="M3.5 12h17M12 3.5c2.5 2.5 3.5 5.5 3.5 8.5s-1 6-3.5 8.5c-2.5-2.5-3.5-5.5-3.5-8.5s1-6 3.5-8.5z" /></>,
  models: <><rect x="7" y="7" width="10" height="10" rx="1.5" /><path d="M10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4" /></>,
  curation: <><path d="M4 6h10M18 6h2M4 12h3M11 12h9M4 18h12" /><circle cx="16" cy="6" r="2" /><circle cx="9" cy="12" r="2" /><circle cx="18" cy="18" r="2" /></>,
  system: <><path d="M3 13h4l2-5 3 9 2.5-6 1.5 2h5" /></>,
  setup: <><path d="M14.5 6.5a4 4 0 0 0-5.3 5L4 16.7 7.3 20l5.2-5.2a4 4 0 0 0 5-5.3l-2.6 2.6-2.3-.6-.6-2.3z" /></>,
  settings: <><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" /></>,
  transactions: <><path d="M6 3h9l4 4v14H6z" /><path d="M14 3v5h5M9 12h7M9 16h5" /></>,
  transfers: <><path d="M7 4v16M7 20l-3-3M7 20l3-3M17 20V4M17 4l-3 3M17 4l3 3" /></>,
  database: <><ellipse cx="12" cy="5.5" rx="8" ry="2.8" /><path d="M4 5.5v13c0 1.5 3.6 2.8 8 2.8s8-1.3 8-2.8v-13" /></>,
  findings: <><path d="M5 21V4M5 4h11l-2 4 2 4H5" /></>,
  anomaly: <><path d="M12 3 2.5 20h19z" /><path d="M12 9v5M12 17h.01" /></>,
  leads: <><path d="M9 18h6M10 21h4" /><path d="M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z" /></>,
  check: <><circle cx="12" cy="12" r="9" /><path d="m8 12.5 2.7 2.7L16 9.5" /></>,
  shield: <><path d="M12 3 4.5 6v5.5c0 4.5 3.2 8 7.5 9.5 4.3-1.5 7.5-5 7.5-9.5V6z" /><path d="m9 12 2 2 4-4" /></>,
  label: <><path d="M3 12 12 3h8v8l-9 9z" /><circle cx="16" cy="8" r="1.5" /></>,
  deposit: <><path d="M4 10 12 4l8 6" /><path d="M5 10v9h14v-9M9 19v-5h6v5" /></>,
};

export function Icon({ name, className, size }: { name: string; className?: string | undefined; size?: number | undefined }) {
  const body = PATHS[name] ?? PATHS.overview;
  return (
    <svg
      className={"icon " + (className ?? "")}
      width={size ?? 16}
      height={size ?? 16}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {body}
    </svg>
  );
}

const NAV_ICON: Record<string, string> = {
  "/": "overview", "/alerts": "alerts", "/chains": "chains", "/providers": "providers", "/coverage": "coverage",
  "/wallets": "wallets", "/flows": "flows", "/graph": "graph", "/connections": "connections", "/clusters": "clusters",
  "/explorer": "explorer", "/signals": "signals", "/research": "research", "/opportunities": "opportunities",
  "/attribution": "attribution", "/strategies": "strategies", "/classification": "classification",
  "/classification/labels": "label", "/classification/entity": "wallets", "/classification/unknown": "investigations",
  "/investigations": "investigations", "/cases": "cases", "/watchlists": "watchlists", "/sources": "sources", "/web": "web",
  "/models": "models", "/curation": "curation", "/system": "system", "/setup": "setup", "/settings": "settings",
};

export function NavIcon({ to }: { to: string }) {
  return <Icon name={NAV_ICON[to] ?? "overview"} className="nav-icon" />;
}

/** Chain glyph: Ethereum diamond or Solana bars, drawn inline. */
export function ChainIcon({ chain, size = 22 }: { chain: string; size?: number }) {
  if (chain === "solana")
    return (
      <svg className="chain-icon chain-icon-sol" width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <circle cx="12" cy="12" r="11" className="chain-disc" />
        <path d="M7 7.5h10l-1.8 2H5.2zM5.2 11h10l1.8 2H7zM7 14.5h10l-1.8 2H5.2z" className="chain-glyph" />
      </svg>
    );
  return (
    <svg className="chain-icon chain-icon-eth" width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <circle cx="12" cy="12" r="11" className="chain-disc" />
      <path d="M12 3.5 7.5 12 12 14.6 16.5 12z" className="chain-glyph" />
      <path d="M7.5 13.1 12 20.5l4.5-7.4L12 15.7z" className="chain-glyph chain-glyph-dim" />
    </svg>
  );
}

export type GlyphTone = "ok" | "warn" | "bad" | "idle" | "info";

/** Status glyph: shape + colour, so state is not conveyed by colour alone. */
export function StatusGlyph({ tone, label }: { tone: GlyphTone; label: string }) {
  return (
    <span className={"glyph glyph-" + tone} role="img" aria-label={label} title={label}>
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
        {tone === "ok" ? <><circle cx="12" cy="12" r="9" /><path d="m8 12.5 2.7 2.7L16 9.5" /></> : null}
        {tone === "warn" ? <><path d="M12 3 2.5 20h19z" /><path d="M12 9v5M12 17h.01" /></> : null}
        {tone === "bad" ? <><circle cx="12" cy="12" r="9" /><path d="m8.5 8.5 7 7M15.5 8.5l-7 7" /></> : null}
        {tone === "info" ? <><circle cx="12" cy="12" r="9" /><path d="M12 11v5M12 8h.01" /></> : null}
        {tone === "idle" ? <><circle cx="12" cy="12" r="9" /><path d="M8 12h8" /></> : null}
      </svg>
    </span>
  );
}

/** Illustrated empty state: a line drawing instead of a paragraph-only box. */
export function EmptyArt({ kind = "empty" }: { kind?: "empty" | "graph" | "clusters" | "search" }) {
  const graph = kind === "clusters" || kind === "graph";
  return (
    <svg className={"empty-art empty-art-" + kind} viewBox="0 0 160 96" width="160" height="96" aria-hidden="true" focusable="false">
      <defs>
        <radialGradient id={"ea-" + kind} cx="50%" cy="50%" r="50%">
          <stop offset="0%" stopColor="#5fd4c4" stopOpacity="0.22" />
          <stop offset="100%" stopColor="#5fd4c4" stopOpacity="0" />
        </radialGradient>
      </defs>
      <ellipse cx="80" cy="50" rx="70" ry="42" fill={"url(#ea-" + kind + ")"} />
      {graph ? (
        <>
          <path d="M40 60 70 34M70 34l34 8M104 42l18 26M70 34 62 70M62 70l42-2M104 42l-2 26" className="ea-edge" />
          <circle cx="40" cy="60" r="7" className="ea-node ea-a" />
          <circle cx="70" cy="34" r="11" className="ea-node ea-b" />
          <circle cx="104" cy="42" r="9" className="ea-node ea-a" />
          <circle cx="62" cy="70" r="6" className="ea-node ea-c" />
          <circle cx="102" cy="68" r="5" className="ea-node ea-c" />
          <circle cx="122" cy="68" r="7" className="ea-node ea-b" />
        </>
      ) : (
        <>
          <rect x="44" y="26" width="72" height="48" rx="8" className="ea-card" />
          <path d="M56 40h36M56 50h48M56 60h24" className="ea-line" />
          <circle cx="112" cy="66" r="14" className="ea-lens" />
          <path d="m122 76 10 10" className="ea-handle" />
        </>
      )}
    </svg>
  );
}
