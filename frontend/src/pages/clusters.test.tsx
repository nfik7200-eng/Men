import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import App from "../App";
import type { ClusterSummary } from "../api/types";
import { installFakeBackend } from "../test/fakeBackend";
import { layoutBubbles } from "./Clusters";

const renderClusters = () =>
  render(
    <MemoryRouter initialEntries={["/clusters"]}>
      <App />
    </MemoryRouter>,
  );

const summary = (id: string, size: number): ClusterSummary => ({
  id, size, basis: "hypothesis", rules: {}, members_preview: [], members_truncated: false, ingested_members: 0,
});

describe("Wallet clusters", () => {
  it("lays bubbles out deterministically, biggest in the centre", () => {
    const a = layoutBubbles([summary("c:x:2", 2), summary("c:x:1", 9)], 700, 400);
    const b = layoutBubbles([summary("c:x:1", 9), summary("c:x:2", 2)], 700, 400);
    expect(a).toEqual(b);
    expect(a[0]).toMatchObject({ id: "c:x:1", x: 350, y: 200 });
    const [big, small] = a;
    if (!big || !small) throw new Error("two bubbles expected");
    expect(big.r).toBeGreaterThan(small.r);
  });

  it("shows the map, movement totals and a cluster's evidence", async () => {
    const user = userEvent.setup();
    installFakeBackend();
    renderClusters();
    expect(await screen.findByText(/2 cluster\(s\) from 77 stored transfer\(s\)/)).toBeInTheDocument();
    expect(screen.getByText(/3 exchange-like deposits/)).toBeInTheDocument();
    expect(screen.getByText(/^Clusters group addresses/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cluster of 2 wallets" }));
    expect(await screen.findByText(/paid the same exchange-like deposit address/)).toBeInTheDocument();
    expect(screen.getByText(/evidence: /)).toBeInTheDocument();
  });

  it("grows the data around a wallet", async () => {
    const user = userEvent.setup();
    installFakeBackend();
    renderClusters();
    await user.type(await screen.findByLabelText("Wallet address"), "0x00000000000000000000000000000000000000aa");
    await user.click(screen.getByRole("button", { name: "Fetch and recluster" }));
    expect(await screen.findByText(/Fetched 1 wallet\(s\) using 12 request\(s\)/)).toBeInTheDocument();
  });
});
