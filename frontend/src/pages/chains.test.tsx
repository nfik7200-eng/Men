import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import App from "../App";
import { installFakeBackend } from "../test/fakeBackend";

describe("chains page", () => {
  it("groups chain facts", async () => {
    installFakeBackend();
    render(
      <MemoryRouter initialEntries={["/chains"]}>
        <App />
      </MemoryRouter>,
    );
    const lists = await screen.findAllByLabelText("Network and head");
    expect(lists.length).toBeGreaterThan(0);
    expect(screen.getAllByLabelText("Connection").length).toBe(lists.length);
    expect(lists[0]?.tagName).toBe("DL");
    expect(within(lists[0] as HTMLElement).getByText("Network")).toBeInTheDocument();
    expect(screen.queryByText("Yes")).toBeNull();
    expect(screen.queryByText("Adapter")).toBeNull();
    expect(screen.getAllByText("Adapter ready, not connected").length).toBe(lists.length);
  });
});
