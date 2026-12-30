import { Link } from "react-router-dom";
import { EmptyState, PageHeader, Panel } from "../components/ui";

/**
 * UI placeholders for the proposed Universal Classification system (architecture proposal, Dec 2026).
 * None of these views call the API: the classification endpoints do not exist yet. Everything shown as
 * an example is illustrative and labelled as such; no classification is presented as an established fact.
 */

const DOMAINS: { id: string; name: string }[] = [
  { id: "D01", name: "Wallets and entities" },
  { id: "D02", name: "Memecoins and token categories" },
  { id: "D03", name: "Smart contracts and Solana programs" },
  { id: "D04", name: "DeFi protocols and applications" },
  { id: "D05", name: "Exchanges, bridges and liquidity pools" },
  { id: "D06", name: "Transactions and execution patterns" },
  { id: "D07", name: "Trading and financial behaviour" },
  { id: "D08", name: "MEV and arbitrage" },
  { id: "D09", name: "Scams, exploits and security indicators" },
  { id: "D10", name: "Governance and ecosystem activity" },
  { id: "D11", name: "NFTs and digital assets" },
  { id: "D12", name: "Cross-chain relationships" },
  { id: "D13", name: "Unknown and emerging activity" },
];

function PreviewBanner() {
  return (
    <div className="preview-banner" role="note" aria-label="Preview notice">
      <span className="preview-tag">Preview</span>
      <div>
        <strong>Design preview, not yet backed by the API.</strong>{" "}
        <span className="muted">
          These views show how the proposed classification system would look. No classification data is loaded or stored
          from this page, and example content is illustrative only.
        </span>
      </div>
    </div>
  );
}

function PreviewLinks({ current }: { current: string }) {
  const links = [
    { to: "/classification", label: "Overview" },
    { to: "/classification/labels", label: "Label search" },
    { to: "/classification/entity", label: "Entity classification" },
    { to: "/classification/unknown", label: "Unknown discovery" },
  ];
  return (
    <nav className="workspace-tabs" aria-label="Classification preview sections">
      {links.map((l) => (
        <Link key={l.to} to={l.to} className={"workspace-tab" + (l.to === current ? " active" : "")} aria-current={l.to === current ? "page" : undefined}>
          {l.label}
        </Link>
      ))}
    </nav>
  );
}

export function ClassificationOverview() {
  return (
    <>
      <PageHeader title="Classification" lede="Universal blockchain intelligence classification and discovery: labels, entity classifications and unknown activity." />
      <PreviewBanner />
      <PreviewLinks current="/classification" />
      <div className="preview-grid">
        <Link className="preview-card" to="/classification/labels">
          <span className="preview-kicker">Taxonomy</span>
          <h2>Label search</h2>
          <p>Find label definitions by name, synonym, domain or behaviour, with version, review status and provenance.</p>
        </Link>
        <Link className="preview-card" to="/classification/entity">
          <span className="preview-kicker">Entities</span>
          <h2>Entity classification</h2>
          <p>See every label a wallet or contract holds at once, with confidence, evidence and how it changed over time.</p>
        </Link>
        <Link className="preview-card" to="/classification/unknown">
          <span className="preview-kicker">Discovery</span>
          <h2>Unknown discovery</h2>
          <p>Review clusters of behaviour the taxonomy cannot explain, and the candidate labels proposed from them.</p>
        </Link>
      </div>
      <Panel title="Taxonomy domains" aside={<span className="muted">13 domains from the proposal</span>}>
        <ul className="taxonomy" aria-label="Taxonomy domains">
          {DOMAINS.map((d) => (
            <li key={d.id}>
              <span>{d.name}</span>
              <span className="mono">{d.id}</span>
            </li>
          ))}
        </ul>
      </Panel>
    </>
  );
}

export function LabelSearchPreview() {
  return (
    <>
      <PageHeader title="Label search" lede="Search curated classification concepts across Ethereum and Solana." />
      <PreviewBanner />
      <PreviewLinks current="/classification/labels" />
      <Panel title="Search labels">
        <form className="preview-controls" onSubmit={(e) => e.preventDefault()} aria-describedby="label-search-note">
          <label className="field">
            Label or synonym
            <input type="search" placeholder="e.g. liquidity provider" disabled />
          </label>
          <label className="field">
            Chain
            <select disabled defaultValue="all">
              <option value="all">All chains</option>
              <option value="ethereum">Ethereum</option>
              <option value="solana">Solana</option>
            </select>
          </label>
          <label className="field">
            Minimum confidence
            <select disabled defaultValue="any">
              <option value="any">Any</option>
              <option value="0.5">0.50</option>
              <option value="0.8">0.80</option>
            </select>
          </label>
          <label className="field">
            Review status
            <select disabled defaultValue="any">
              <option value="any">Any</option>
              <option value="approved">Approved</option>
              <option value="proposed">Proposed</option>
            </select>
          </label>
          <button type="submit" className="btn btn-primary" disabled>
            Search
          </button>
        </form>
        <p className="note" id="label-search-note">Controls are disabled until the classification API is available.</p>
      </Panel>
      <Panel title="Results">
        <EmptyState title="No label registry connected">
          Label definitions will appear here once the taxonomy registry and its search endpoint are implemented.
        </EmptyState>
      </Panel>
    </>
  );
}

export function EntityClassificationPreview() {
  return (
    <>
      <PageHeader title="Entity classification" lede="Multiple simultaneous labels per wallet or contract, with confidence, evidence and classification history." />
      <PreviewBanner />
      <PreviewLinks current="/classification/entity" />
      <Panel title="Look up an entity">
        <form className="preview-controls" onSubmit={(e) => e.preventDefault()}>
          <label className="field">
            Chain
            <select disabled defaultValue="ethereum">
              <option value="ethereum">Ethereum</option>
              <option value="solana">Solana</option>
            </select>
          </label>
          <label className="field grow">
            Wallet or contract address
            <input type="text" placeholder="0x… or Solana address" disabled />
          </label>
          <button type="submit" className="btn btn-primary" disabled>
            Classify
          </button>
        </form>
      </Panel>
      <div className="grid grid-2">
        <Panel title="Simultaneous labels" aside={<span className="mock-note">Illustrative example</span>}>
          <div className="label-chips" aria-label="Example labels">
            <span className="label-chip c90">Whale <span className="bar" aria-hidden="true"><i /></span><span className="conf">0.90</span></span>
            <span className="label-chip c80">Early token buyer <span className="bar" aria-hidden="true"><i /></span><span className="conf">0.80</span></span>
            <span className="label-chip c70">Liquidity provider <span className="bar" aria-hidden="true"><i /></span><span className="conf">0.72</span></span>
            <span className="label-chip c60">High-frequency trader <span className="bar" aria-hidden="true"><i /></span><span className="conf">0.61</span></span>
          </div>
          <p className="note">Example only. Confidence bars show the intended layout, not a measured result.</p>
        </Panel>
        <Panel title="Classification history" aside={<span className="mock-note">Illustrative example</span>}>
          <ol className="timeline">
            <li><span className="when">First seen</span>Early token buyer</li>
            <li><span className="when">Later</span>Liquidity provider added</li>
            <li><span className="when">Latest</span>Whale · high-frequency trader</li>
          </ol>
        </Panel>
      </div>
    </>
  );
}

export function UnknownDiscoveryPreview() {
  return (
    <>
      <PageHeader title="Unknown discovery" lede="Behaviour the taxonomy cannot explain yet, clustered and proposed as candidate labels for review." />
      <PreviewBanner />
      <PreviewLinks current="/classification/unknown" />
      <div className="grid grid-2">
        <Panel title="Unknown clusters">
          <EmptyState title="No discovery results connected">
            Clusters of unexplained behaviour will be listed here with their size, chains and first-seen time.
          </EmptyState>
        </Panel>
        <Panel title="Candidate labels">
          <EmptyState title="No candidates connected">
            Proposed labels will appear here with supporting evidence. Candidates stay unconfirmed until a reviewer approves them.
          </EmptyState>
        </Panel>
      </div>
    </>
  );
}
