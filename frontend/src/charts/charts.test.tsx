import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { BarChart, StackedBar } from "./index";

describe("chart kit", () => {
  it("exposes values as a table", () => {
    render(
      <StackedBar
        label="Providers by state"
        segments={[
          { key: "healthy", label: "Healthy", value: 3, tone: "ok" },
          { key: "unavailable", label: "Unavailable", value: 1, tone: "bad" },
        ]}
      />,
    );
    const table = screen.getByRole("table", { name: "Providers by state" });
    expect(within(table).getByRole("row", { name: /Healthy 3/ })).toBeInTheDocument();
    expect(within(table).getByRole("row", { name: /Unavailable 1/ })).toBeInTheDocument();
  });

  it("shows empty text when total is 0", () => {
    render(<StackedBar label="Runs" segments={[{ key: "ok", label: "Completed", value: 0, tone: "ok" }]} />);
    expect(screen.getByText("No data yet")).toBeInTheDocument();
  });

  it("never draws a null value as zero", () => {
    render(
      <StackedBar
        label="Verification"
        segments={[
          { key: "c", label: "Corroborated", value: 5, tone: "ok" },
          { key: "x", label: "Conflicted", value: null, tone: "bad" },
        ]}
      />,
    );
    expect(within(screen.getByRole("table")).getByRole("row", { name: /Conflicted Not retrieved/ })).toBeInTheDocument();
  });

  it("hides the SVG from assistive tech", () => {
    const { container } = render(
      <BarChart label="Runs by status" bars={[{ key: "a", label: "Completed", value: 2, tone: "ok" }]} />,
    );
    expect(container.querySelector("[data-chart]")).toHaveAttribute("aria-hidden", "true");
  });

  it("gives the bar chart the same table", () => {
    render(<BarChart label="Runs by status" bars={[{ key: "a", label: "Completed", value: 2, tone: "ok" }]} unit="runs" />);
    expect(within(screen.getByRole("table", { name: "Runs by status" })).getByRole("row", { name: /Completed 2/ })).toBeInTheDocument();
  });

  it("keeps no focusable element inside the hidden chart", () => {
    const { container } = render(
      <>
        <StackedBar label="A" segments={[{ key: "a", label: "A", value: 2, tone: "ok" }]} />
        <BarChart label="B" bars={[{ key: "b", label: "B", value: 2, tone: "ok" }]} />
      </>,
    );
    const charts = container.querySelectorAll("[data-chart]");
    expect(charts).toHaveLength(2);
    for (const chart of charts) {
      // tabindex="-1" layers are not tab stops; anything >= 0 would trap keyboard focus under aria-hidden.
      const tabStops = [...chart.querySelectorAll("[tabindex]")].filter((el) => Number(el.getAttribute("tabindex")) >= 0);
      expect(tabStops).toHaveLength(0);
    }
  });

  it("puts the drawn shapes under the tone class so the colour reaches them", () => {
    vi.stubGlobal("matchMedia", (q: string) => ({
      matches: true, media: q, addEventListener: () => undefined, removeEventListener: () => undefined,
    }));
    const { container } = render(
      <>
        <StackedBar label="A" segments={[{ key: "a", label: "A", value: 2, tone: "ok" }, { key: "b", label: "B", value: 1, tone: "bad" }]} />
        <BarChart label="B" bars={[{ key: "c", label: "C", value: 2, tone: "warn" }]} />
      </>,
    );
    for (const tone of ["ok", "bad", "warn"]) {
      const shapes = container.querySelectorAll(`.chart-${tone} path, .chart-${tone} rect, path.chart-${tone}, rect.chart-${tone}`);
      expect(shapes.length, tone).toBeGreaterThan(0);
    }
    vi.unstubAllGlobals();
  });
});
