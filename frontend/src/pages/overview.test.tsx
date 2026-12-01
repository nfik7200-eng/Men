import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import App from "../App";
import { installFakeBackend } from "../test/fakeBackend";

type Json = Record<string, unknown>;

const renderAt = (path = "/") =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  );

const urlOf = (input: RequestInfo | URL): string =>
  typeof input === "string" ? input : input instanceof URL ? input.href : input.url;

/** Install the fake backend, then rewrite the summary and optionally fail chosen paths. */
function backend(opts: { summary?: (s: Json) => Json; fail?: string[]; health?: Json; unread?: number } = {}) {
  const { fetchMock } = installFakeBackend();
  const base = fetchMock.getMockImplementation();
  if (!base) throw new Error("fake backend has no implementation");
  fetchMock.mockImplementation(async (input, init) => {
    const url = urlOf(input);
    if (opts.fail?.some((p) => url.endsWith(p)))
      return new Response(JSON.stringify({ error: { code: "internal", message: "boom" } }), {
        status: 500,
        headers: { "Content-Type": "application/json" },
      });
    if (opts.unread !== undefined && url.includes("/alerts?"))
      return new Response(JSON.stringify({ data_origin: "stored_observations", total: opts.unread, unread: opts.unread, limit: 1, offset: 0, items: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    const res = await base(input, init);
    if (opts.health && url.endsWith("/health")) {
      const body = (await res.json()) as Json;
      return new Response(JSON.stringify({ ...body, ...opts.health }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    if (opts.summary && url.endsWith("/dashboard/summary")) {
      const body = (await res.json()) as Json;
      return new Response(JSON.stringify(opts.summary(body)), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    return res;
  });
}

const quiet = (s: Json): Json => ({
  ...s,
  providers: { ...(s.providers as Json), healthy: 10, untested: 0, unavailable: 0, degraded: 0 },
  chains: (s.chains as Json[]).map((c) => ({ ...c, connected: true })),
});

const region = (name: string) => screen.findByRole("region", { name });
const panelOf = (heading: string) => {
  const h = screen.getByRole("heading", { level: 2, name: heading });
  const section = h.closest("section");
  if (!(section instanceof HTMLElement)) throw new Error(`no section for ${heading}`);
  return section;
};

describe("overview", () => {
  it("lists attention items with links", async () => {
    backend({ summary: (s) => ({ ...s, providers: { ...(s.providers as Json), unavailable: 2 } }) });
    renderAt("/");
    const attention = await region("Needs attention");
    expect(await within(attention).findByText("2 providers unavailable")).toBeInTheDocument();
    const link = within(attention).getByRole("link", { name: "Providers: 2 providers unavailable" });
    expect(link).toHaveAttribute("href", "/providers");
    expect(link).toHaveTextContent(/^Providers$/);
  });

  it("says when nothing needs attention", async () => {
    backend({ summary: quiet, unread: 0 });
    renderAt("/");
    const attention = await region("Needs attention");
    expect(await within(attention).findByText("Nothing needs attention.")).toBeInTheDocument();
  });

  it("does not claim all-clear when the health check fails", async () => {
    backend({ summary: quiet, unread: 0, fail: ["/health"] });
    renderAt("/");
    const attention = await region("Needs attention");
    expect(await within(attention).findByText("Health check unavailable")).toBeInTheDocument();
    expect(within(attention).queryByText("Nothing needs attention.")).toBeNull();
  });

  it("does not claim all-clear when the alert count fails", async () => {
    backend({ summary: quiet, fail: ["/alerts?unread=true&limit=1"] });
    renderAt("/");
    const attention = await region("Needs attention");
    expect(await within(attention).findByText("Alert count unavailable")).toBeInTheDocument();
    expect(within(attention).queryByText("Nothing needs attention.")).toBeNull();
  });

  it("lists unread alerts with a link to Alerts", async () => {
    backend({ summary: quiet, unread: 3 });
    renderAt("/");
    const attention = await region("Needs attention");
    expect(await within(attention).findByText("3 unread alerts")).toBeInTheDocument();
    expect(within(attention).getByRole("link", { name: "Alerts: 3 unread alerts" })).toHaveAttribute("href", "/alerts");
  });

  it("still lists health and alert items when the summary fails", async () => {
    backend({ fail: ["/dashboard/summary"], health: { database: "unavailable" }, unread: 1 });
    renderAt("/");
    const attention = await region("Needs attention");
    expect(await within(attention).findByText("Database unavailable")).toBeInTheDocument();
    expect(within(attention).getByText("1 unread alert")).toBeInTheDocument();
    expect(within(attention).getByText("Request failed")).toBeInTheDocument();
    expect(within(attention).getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(within(attention).queryByText("Nothing needs attention.")).toBeNull();
  });

  it("renders attention when intel fails", async () => {
    backend({ fail: ["/intelligence/status"] });
    renderAt("/");
    const attention = await region("Needs attention");
    expect(await within(attention).findByText("No healthy RPC provider")).toBeInTheDocument();
    await screen.findByText("Request failed");
    const verification = panelOf("Verification");
    expect(within(verification).getByText("Request failed")).toBeInTheDocument();
    expect(within(verification).getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("shows data held as figures", async () => {
    backend({ summary: (s) => ({ ...s, transactions_stored: 1234 }) });
    renderAt("/");
    const figures = await screen.findByLabelText("Data held");
    expect(within(figures).getByText("Transactions")).toBeInTheDocument();
    expect(within(figures).getByText("1,234")).toBeInTheDocument();
  });

  it("charts providers by state", async () => {
    backend();
    renderAt("/");
    const table = await screen.findByRole("table", { name: "Providers by state" });
    expect(within(table).getByRole("row", { name: /Healthy/ })).toBeInTheDocument();
  });

  it("keeps the empty-ingest notice", async () => {
    backend();
    renderAt("/");
    expect(await screen.findByText(/Retrieve recent activity/)).toBeInTheDocument();
  });

  it("shows the attention list before the bands and figures", async () => {
    backend();
    renderAt("/");
    const attention = await region("Needs attention");
    const figures = await screen.findByLabelText("Data held");
    expect(attention.compareDocumentPosition(figures) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});
