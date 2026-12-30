import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type DetectiveCaseFile } from "../../api/client";
import { Address, shortId } from "../../components/Address";
import { EmptyState, ErrorState, Loading, Panel, Pill } from "../../components/ui";
import { fmtCount, fmtTime, humanize } from "../../lib/format";
import { useApi } from "../../lib/useApi";

function riskTone(level: string): "ok" | "warn" | "bad" | "info" {
  if (level === "critical" || level === "high") return "bad";
  if (level === "medium") return "warn";
  return "ok";
}

export default function DetectiveTab({ chain, address, onCaseOpened }: { chain: string; address: string; onCaseOpened?: () => void }) {
  const [hops, setHops] = useState(3);
  const [opening, setOpening] = useState(false);
  const [openedId, setOpenedId] = useState<number | null>(null);
  const [openErr, setOpenErr] = useState<string | null>(null);

  const cf = useApi<DetectiveCaseFile>(
    () => api.detectiveCaseFile(chain, address, { max_hops: hops }),
    [chain, address, hops]
  );

  async function handleOpenCase() {
    setOpening(true);
    setOpenErr(null);
    try {
      const res = await api.openDetectiveCase(chain, address, { max_hops: hops });
      setOpenedId(res.investigation_id);
      onCaseOpened?.();
    } catch (err) {
      setOpenErr(err instanceof Error ? err.message : "Could not open case");
    } finally {
      setOpening(false);
    }
  }

  return (
    <div className="stack">
      <Panel title="Detective Case File">
        <div className="row" style={{ gap: "0.75rem", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between" }}>
          <label className="field" style={{ margin: 0 }}>
            Trace depth
            <select value={hops} onChange={(e) => setHops(Number(e.target.value))}>
              <option value={1}>1 hop</option>
              <option value={2}>2 hops</option>
              <option value={3}>3 hops</option>
              <option value={4}>4 hops</option>
            </select>
          </label>
          <div className="row" style={{ gap: "0.5rem", alignItems: "center" }}>
            <button className="btn" type="button" onClick={handleOpenCase} disabled={opening || cf.status !== "ready"}>
              {opening ? "Opening..." : "Open Investigation Case"}
            </button>
            {openedId ? (
              <Link className="btn" to={`/investigations/${openedId}`}>View Case #{openedId}</Link>
            ) : null}
          </div>
        </div>
        {openErr ? <p className="muted" style={{ color: "var(--bad)" }}>{openErr}</p> : null}
      </Panel>

      {cf.status === "loading" ? <Loading label="Building Detective Case File..." /> : null}
      {cf.status === "error" ? <ErrorState error={cf.error} onRetry={cf.reload} /> : null}
      {cf.status === "ready" ? <CaseFileBody data={cf.data} /> : null}
    </div>
  );
}

function CaseFileBody({ data }: { data: DetectiveCaseFile }) {
  const { subject, risk_assessment: risk, suspicious_patterns: patterns, funding_and_cashout: fc } = data;
  const walletLink = (addr: string) => `/wallets/${encodeURIComponent(subject.chain)}/${encodeURIComponent(addr)}/detective`;

  return (
    <>
      <div className="grid grid-2">
        <Panel title="Risk Assessment">
          <div className="row" style={{ gap: "0.6rem", alignItems: "center", marginBottom: "0.5rem", flexWrap: "wrap" }}>
            <strong style={{ fontSize: "1.4rem" }}>{risk.risk_score} / 100</strong>
            <Pill tone={riskTone(risk.risk_level)}>{humanize(risk.risk_level)} risk</Pill>
            {subject.entity_name ? <Pill tone="info">{subject.entity_name}</Pill> : null}
          </div>
          <p>{risk.verdict}</p>
          {risk.drivers.length > 0 ? (
            <ul className="list">
              {risk.drivers.map((d, i) => <li key={i}>{d}</li>)}
            </ul>
          ) : null}
        </Panel>

        <Panel title="Subject Profile & Roles">
          <dl className="kv">
            <dt>Roles</dt>
            <dd>
              {subject.roles.length === 0 ? (
                <span className="muted">unclassified</span>
              ) : (
                subject.roles.map((r) => <Pill key={r} tone={r.includes("scam") || r === "mixer" ? "bad" : "info"}>{humanize(r)}</Pill>)
              )}
            </dd>
            <dt>Transactions / Transfers</dt>
            <dd className="num">{fmtCount(subject.transaction_count)} / {fmtCount(subject.transfer_count)}</dd>
            <dt>Contracts deployed</dt>
            <dd className="num">{fmtCount(subject.contracts_deployed)}</dd>
            <dt>Observed window</dt>
            <dd>{fmtTime(subject.first_seen)} -&gt; {fmtTime(subject.last_seen)}</dd>
          </dl>
          <p className="note">{data.coverage_note}</p>
        </Panel>
      </div>

      <Panel title={`Suspicious Patterns (${patterns.length})`}>
        {patterns.length === 0 ? (
          <EmptyState title="No suspicious patterns detected">
            None of the six forensic detectors (peel chain, mixer exposure, rug-pull deployer, wash trading, sudden drain, rapid fan-out) fired on the stored observations.
          </EmptyState>
        ) : (
          <ul className="list">
            {patterns.map((p, idx) => (
              <li key={`${p.pattern}-${idx}`}>
                <div className="row" style={{ gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
                  <Pill tone={riskTone(p.severity)}>{humanize(p.severity)}</Pill>
                  <strong>{p.title}</strong>
                  <span className="muted">({Math.round(p.confidence * 100)}% conf)</span>
                </div>
                <p style={{ margin: "0.25rem 0 0" }}>{p.summary}</p>
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <div className="grid grid-2">
        <Panel title={`Funding Sources (${fc.funding_sources.length})`}>
          {fc.funding_sources.length === 0 ? (
            <p className="muted">No inbound funding paths observed in stored data.</p>
          ) : (
            <ul className="list">
              {fc.funding_sources.slice(0, 10).map((fp, i) => (
                <li key={i}>
                  <Link to={walletLink(fp.source)}>{fp.source_entity || shortId(fp.source)}</Link>{" "}
                  <Pill tone="info">{fp.hops} hop{fp.hops > 1 ? "s" : ""}</Pill>{" "}
                  <strong>{fp.amount_display}</strong>
                  {fp.source_roles.map((r) => <Pill key={r} tone="info">{humanize(r)}</Pill>)}
                  <div className="muted">{fmtTime(fp.timestamp)}</div>
                </li>
              ))}
            </ul>
          )}
        </Panel>

        <Panel title={`Cash-Out & Outbound Paths (${fc.cashout_destinations.length})`}>
          {fc.cashout_destinations.length === 0 ? (
            <p className="muted">No outbound paths observed in stored data.</p>
          ) : (
            <ul className="list">
              {fc.cashout_destinations.slice(0, 10).map((cp, i) => (
                <li key={i}>
                  <Link to={walletLink(cp.destination)}>{cp.destination_entity || shortId(cp.destination)}</Link>{" "}
                  <Pill tone={cp.is_cashout_endpoint ? "warn" : "info"}>{cp.hops} hop{cp.hops > 1 ? "s" : ""}</Pill>{" "}
                  <strong>{cp.amount_display}</strong>
                  {cp.destination_roles.map((r) => <Pill key={r} tone={r === "mixer" ? "bad" : "info"}>{humanize(r)}</Pill>)}
                  <div className="muted">{fmtTime(cp.timestamp)}</div>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>

      <div className="grid grid-2">
        <Panel title={`Linked Wallets / Cluster (${data.linked_wallet_count})`}>
          {data.linked_wallets.length === 0 ? (
            <p className="muted">No linked cluster wallets observed yet.</p>
          ) : (
            <ul className="list">
              {data.linked_wallets.slice(0, 12).map((lw) => (
                <li key={lw.address}>
                  <Link to={walletLink(lw.address)}>{lw.entity_name || shortId(lw.address)}</Link>{" "}
                  <span className="muted">({Math.round(lw.confidence * 100)}%)</span>{" "}
                  {lw.reasons.map((r) => <Pill key={r} tone="info">{humanize(r)}</Pill>)}
                  {lw.details.length > 0 ? <div className="muted">{lw.details.join(" · ")}</div> : null}
                </li>
              ))}
            </ul>
          )}
        </Panel>

        <Panel title={`Top Counterparties (${data.counterparty_count})`}>
          {data.counterparties.length === 0 ? (
            <p className="muted">No counterparties observed in stored data.</p>
          ) : (
            <ul className="list">
              {data.counterparties.slice(0, 12).map((cp) => (
                <li key={cp.address}>
                  <Link to={walletLink(cp.address)}>{cp.entity_name || <Address value={cp.address} />}</Link>{" "}
                  {cp.roles.map((r) => <Pill key={r} tone={r === "mixer" ? "bad" : "info"}>{humanize(r)}</Pill>)}
                  <div className="muted">
                    in: {cp.inbound_count} ({cp.inbound_amount}) · out: {cp.outbound_count} ({cp.outbound_amount})
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>
    </>
  );
}
