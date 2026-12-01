import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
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
});
