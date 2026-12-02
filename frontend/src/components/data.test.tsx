import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Address } from "./Address";
import { DataTable, type Column } from "./DataTable";
import { Grade } from "./Grade";
import { Figures } from "./ui";

const ADDR = "0x00000000000000000000000000000000000000aa";

function mockNarrow(narrow: boolean) {
  vi.stubGlobal("matchMedia", (q: string) => ({
    matches: narrow && q.includes("max-width"),
    media: q,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
}

afterEach(() => vi.unstubAllGlobals());

describe("Address", () => {
  it("truncates in the middle, keeps the full value accessible and copies it", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<Address value={ADDR} />);
    expect(screen.getByText("0x000000…0000aa")).toHaveAttribute("title", ADDR);
    await user.click(screen.getByRole("button", { name: "Copy address" }));
    expect(writeText).toHaveBeenCalledWith(ADDR);
    expect(await screen.findByText("Copied")).toBeInTheDocument();
  });

  it("shows short values whole", () => {
    render(<Address value="native" copy={false} />);
    expect(screen.getByText("native")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });
});

type Row = { id: string; kind: string; amount: string };
const rows: Row[] = [
  { id: "tx1", kind: "transfer", amount: "10" },
  { id: "tx2", kind: "swap", amount: "—" },
];
const columns: Column<Row>[] = [
  { key: "id", header: "Transaction", render: (r) => r.id, priority: 1 },
  { key: "kind", header: "Kind", render: (r) => r.kind, priority: 2 },
  { key: "amount", header: "Amount", render: (r) => r.amount, priority: 3, numeric: true },
];

describe("DataTable", () => {
  it("renders a table on wide screens", () => {
    mockNarrow(false);
    render(<DataTable caption="Transfers" rows={rows} columns={columns} rowKey={(r) => r.id} />);
    const table = screen.getByRole("table", { name: "Transfers" });
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Transaction", "Kind", "Amount"]);
  });

  it("renders cards on narrow screens with the priority-1 column as the title", () => {
    mockNarrow(true);
    render(<DataTable caption="Transfers" rows={rows} columns={columns} rowKey={(r) => r.id} />);
    expect(screen.queryByRole("table")).toBeNull();
    const list = screen.getByRole("list", { name: "Transfers" });
    const cards = within(list).getAllByRole("listitem");
    expect(cards).toHaveLength(2);
    const first = within(cards[0] as HTMLElement);
    expect(first.getByRole("heading", { name: "tx1" })).toBeInTheDocument();
    expect(first.getByText("Kind")).toBeInTheDocument();
    expect(first.getByText("transfer")).toBeInTheDocument();
  });

  it("shows an empty message instead of an empty table", () => {
    mockNarrow(false);
    render(<DataTable caption="Transfers" rows={[]} columns={columns} rowKey={(r) => r.id} empty="No transfers stored" />);
    expect(screen.getByText("No transfers stored")).toBeInTheDocument();
    expect(screen.queryByRole("table")).toBeNull();
  });
});

describe("Grade", () => {
  it("always shows text, with a shape class per evidence kind", () => {
    const { container } = render(<Grade kind="model_prediction" />);
    expect(screen.getByText("Model prediction")).toBeInTheDocument();
    expect(container.querySelector(".grade-model_prediction")).not.toBeNull();
  });

  it("shows an unknown kind as plain text rather than guessing a grade", () => {
    render(<Grade kind="something_new" />);
    expect(screen.getByText("something new")).toBeInTheDocument();
  });
});

describe("Figures", () => {
  it("lists figures with missing values marked, not zeroed", () => {
    render(<Figures label="Data held" items={[{ label: "Wallets", value: 1204 }, { label: "Blocks", value: null }]} />);
    const dl = screen.getByLabelText("Data held");
    expect(within(dl).getByText("1,204")).toBeInTheDocument();
    expect(within(dl).getByText("Not retrieved")).toBeInTheDocument();
    expect(within(dl).queryByText("0")).toBeNull();
  });
  it("shows the reason in place of a missing value", () => {
    render(<Figures label="Position" items={[{ label: "Cursor", value: null, hint: "Not started: the cursor is not set" }]} />);
    expect(screen.getByText("Not started: the cursor is not set")).toBeInTheDocument();
    expect(screen.queryByText("Not retrieved")).toBeNull();
  });
  it("shows the hint under a present value", () => {
    render(<Figures label="Held" items={[{ label: "Wallets", value: 5, hint: "since January" }]} />);
    expect(screen.getByText("5")).toBeInTheDocument();
    expect(screen.getByText("since January")).toBeInTheDocument();
  });
  it("renders a real zero as 0, not as missing", () => {
    render(<Figures label="Held" items={[{ label: "Wallets", value: 0 }]} />);
    expect(screen.getByText("0")).toBeInTheDocument();
    expect(screen.queryByText("Not retrieved")).toBeNull();
  });
});

describe("DataTable sorting", () => {
  type Row = { id: string; n: number | null };
  const rows: Row[] = [{ id: "a", n: 2 }, { id: "b", n: null }, { id: "c", n: 9 }];
  const columns: Column<Row>[] = [
    { key: "id", header: "Id", priority: 1, render: (r) => r.id },
    { key: "n", header: "N", priority: 2, numeric: true, render: (r) => r.n ?? "—", sortValue: (r) => r.n },
  ];
  const order = () => screen.getAllByRole("row").slice(1).map((r) => within(r).getAllByRole("cell")[0]?.textContent);

  it("sorts by a column and announces it with aria-sort", async () => {
    const user = userEvent.setup();
    render(<DataTable caption="T" rowKey={(r) => r.id} rows={rows} columns={columns} />);
    expect(screen.getByRole("columnheader", { name: "Id" })).not.toHaveAttribute("aria-sort", "ascending");
    expect(screen.queryByRole("button", { name: "Id" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "N" }));
    expect(screen.getByRole("columnheader", { name: "N" })).toHaveAttribute("aria-sort", "ascending");
    expect(order()).toEqual(["a", "c", "b"]);
    await user.click(screen.getByRole("button", { name: "N" }));
    expect(screen.getByRole("columnheader", { name: "N" })).toHaveAttribute("aria-sort", "descending");
    expect(order()).toEqual(["c", "a", "b"]);
  });

  it("honours initialSort and sorts strings with localeCompare", () => {
    const strs = [{ id: "a", n: 1 }, { id: "b", n: 1 }];
    render(<DataTable caption="T" rowKey={(r) => r.id} rows={strs}
      initialSort={{ key: "id", dir: "desc" }}
      columns={[{ key: "id", header: "Id", priority: 1, render: (r) => r.id, sortValue: (r) => r.id }]} />);
    expect(order()).toEqual(["b", "a"]);
  });

  it("uses the same sorted order in the narrow card view", () => {
    mockNarrow(true);
    render(<DataTable caption="T" rowKey={(r) => r.id} rows={rows} columns={columns} initialSort={{ key: "n", dir: "desc" }} />);
    expect(screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual(["c", "a", "b"]);
  });
});
