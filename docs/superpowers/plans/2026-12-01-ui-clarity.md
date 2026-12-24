# UI Clarity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the BIP web app easier to read at a glance. Overview shows what needs attention first. Numbers are grouped and charted instead of shown as walls of tiles. Navigation is shorter, and the whole app shares one professional visual system.

**Architecture:** Visual tokens and self-hosted fonts are set once in `tokens.css`. A small chart kit in `src/charts/` wraps Recharts, so pages never import Recharts directly (the same rule as provider SDKs in the backend). A pure `deriveAttention()` turns stored data into a triage list. Overview, the sidebar, Chains, Providers, Coverage and Wallets are rebuilt on these parts. Other pages pick up the new look through shared CSS without code changes.

**Tech Stack:** React 19, react-router 7, Vite 8, Vitest 5 + Testing Library, TypeScript 6. New dependencies: `recharts@^3.11.3` (MIT), `@fontsource/atkinson-hyperlegible-next@^5.3.0` and `@fontsource/atkinson-hyperlegible-mono@^5.3.0` (OFL-1.1). All were checked on npm on 2026-12-01.

**Spec:** `docs/FRONTEND_ARCHITECTURE.md` §2.1, §6, §7 and §8 (this plan updates them in Task 1 and Task 7), plus the owner answers of 2026-12-01 below.

## Owner answers (2026-12-01)

- **Scope:** shell, Overview and the shared kit, then apply the kit to Chains, Providers, Coverage and Wallets. Other pages get the new look from shared CSS only.
- **Navigation:** regroup it. Every route stays.
- **Fonts:** self-host Atkinson Hyperlegible Next for text and Atkinson Hyperlegible Mono for identifiers.
- **Charts:** use a chart library. This plan picks Recharts because it draws SVG, which can be styled with CSS tokens, read by screen readers and checked under the CSP. Canvas libraries such as uPlot can't be tested in jsdom.

## Design direction

**Subject:** a console for one owner who reads on-chain evidence of uncertain strength. **Main job:** within five seconds, show what is wrong or waiting. Then make it one click to drill in. Every number must show whether it was observed, is missing, or was never retrieved.

**Palette** (dark only, the owner's decision from 2026-11-06). The base is lifted slightly off black, toward slate ink, so it doesn't read as the generic near-black-plus-neon look. The accent stays.

| Token | Value | Role |
|---|---|---|
| `--bg` | `#0f1518` | page |
| `--surface` | `#151c20` | panels |
| `--surface-2` | `#1c252a` | table heads, inset rows |
| `--text` | `#dfe7e9` | body |
| `--accent` | `#4fb8a8` | links, focus, current nav (unchanged) |
| `--attention` | `#e0b354` | the attention rail only (it replaces nothing; `--warn` stays for pills) |

`--muted`, `--faint`, `--line`, `--line-2`, `--control-border` and the state colours keep their current values unless the Task 1 contrast test fails on the new surfaces. If it fails, raise the failing token until the test passes, and record the new value in §6.2.

**Type:** Atkinson Hyperlegible Next (weights 400 and 600) for all text. Atkinson Hyperlegible Mono (400) only for addresses, hashes, block numbers and raw amounts. Both faces tell 0 from O and 1 from l, which matters when the owner reads addresses. The scale is unchanged (12/13/14/16/20/26). `h1` is 26/600 with `letter-spacing: -0.015em`. Numbers in tables and figures use `font-variant-numeric: tabular-nums` in the text face, not in mono.

**Layout of Overview** (left-aligned, one column of bands):

```
Overview                                        Checked 12:04
┌ Needs attention (3) ──────────────────────────────────────┐  ← the one bold element:
│ ▌ 2 RPC providers unavailable                  Providers  │    4px --attention rail,
│ ▌ Ethereum: configured, not connected          Chains     │    16px text, each row
│ ▌ 4 unread alerts                              Alerts     │    links to where it is fixed
└───────────────────────────────────────────────────────────┘
┌ Ethereum ● ─────┐┌ Solana ● ───────┐┌ System ● ──────────┐
│ head 20,000,000 ││ slot 300,000,000││ database ok         │
│ 1,204 tx stored ││ 88 tx stored    ││ writes allowed      │
│ last 11:58      ││ last 11:40      ││ BIP 0.1.0           │
└─────────────────┘└─────────────────┘└─────────────────────┘
┌ Data held ───────────────┐┌ Verification ─────────────────┐
│ Wallets            1,204 ││ ███████████░░░░░▒              │
│ Transactions      52,110 ││ corroborated · unverified ·    │
│ Transfers         80,442 ││ conflicted (legend + numbers)  │
│ Watchlisted           12 │└────────────────────────────────┘
│ Open investigations    3 │┌ Providers by state ────────────┐
└──────────────────────────┘│ ████████░░░▒▒  healthy …       │
                            │ Ingestion runs (bar per status)│
                            └────────────────────────────────┘
┌ Recent findings ─────────┐┌ Recent activity ───────────────┐
```

**Principles:**
1. The attention list is the one loud thing. Everything else is quiet: no shadows, no gradients, one radius per role (§6.3).
2. A number appears once, beside its label, in a figure list or a chart, never as a tile with nothing around it to compare it to.
3. Missing is not zero. A chart never draws a missing value as a zero-length bar. It says "not retrieved".
4. Sentence case everywhere. No uppercase tags, no mono labels, no "·"-joined meta strings in rebuilt components.
5. Evidence grades (§6.4) stay the signature visual language. The new parts must not compete with them.

**Checked against the defaults:** the first draft kept the 7-tile stat strip and only restyled it. That is the generic "big number, small label" treatment, so it was replaced by figure lists and proportion bars. The draft palette kept `--bg #0b0f12`, which is close to the near-black-plus-accent cliché, so the base was lifted toward slate ink. The `Placeholder` uppercase mono tag broke §6.1's own rule and is fixed in Task 3.

## Global Constraints

- $0: the only new packages are the three named above. No CDN, no fonts fetched at runtime.
- CSP stays `style-src 'self'` in production (`src/csp.ts`). No `<style>` injection and no `style=""` attributes in HTML. React `style` props set through the DOM are allowed.
- Dark only. Contrast: text ≥ 4.5:1 and non-text UI ≥ 3:1 on `--surface` and `--surface-2`.
- Touch targets ≥ 44 px under `pointer: coarse` and ≥ 32 px otherwise. No page-level horizontal scroll at 390 px or 1360 px (§7).
- `prefers-reduced-motion` disables chart animation. Charts set `isAnimationActive={false}` when it matches.
- Only `src/charts/**` may import `recharts`. ESLint enforces this.
- Sentence case and active voice. A button says what happens (§8).
- Missing data shows as "Not retrieved" or "—", never `0` (CLAUDE.md principle 8).
- No model identifiers in code, docs or commits. Commits are imperative and say why. Push to `origin/claude/modest-fermi-0yklvj` only.
- Checks for every task: `npm run typecheck`, `npm run lint`, `npm test` (in `frontend/`), all green.

## Review Focus

1. **Partial summary data.** `intelStatus` or the unread-alerts call fails while `summary` loads. Overview must still show the attention list built from what did load, with no item invented from the missing call. Test in Task 5 (`skips rules whose input is null`) and Task 6 (`renders attention when intel fails`).
2. **All-zero or empty categories in charts.** For example, a fresh database with 0 providers or 0 runs. `StackedBar` must show "No data yet", not an empty or NaN-width bar. Test in Task 2 (`shows empty text when total is 0`).
3. **Production CSP and Recharts.** A built preview must render charts with no CSP violation in the console. Check in Task 10 (an e2e smoke on `vite preview`).
4. **Narrow screens.** The new chart cards and attention rows must not cause horizontal scroll at 390 px, and long provider ids must wrap. Check in Task 10 (`e2e/layout.mjs` on every route) and Task 6 (CSS `overflow-wrap: anywhere` on `.attention-row`).
5. **Keyboard and screen readers on charts.** SVG charts are `aria-hidden`. The same numbers must be in a visually hidden table, so nothing is shown only as a picture. Test in Task 2 (`exposes values as a table`).

---

### Task 1: Tokens, fonts and the contrast guard

**Files:**
- Modify: `frontend/package.json`, `frontend/package-lock.json` (via npm)
- Modify: `frontend/src/main.tsx` (font imports)
- Modify: `frontend/src/styles/tokens.css`, `frontend/src/styles.css:39-60` (base rules)
- Create: `frontend/src/styles/contrast.ts`, `frontend/src/styles/contrast.test.ts`
- Modify: `docs/FRONTEND_ARCHITECTURE.md` §6.2, §6.3, §12 item 1; `DECISIONS.md` (new ADR, Proposed)

**Interfaces:**
- Produces: `contrastRatio(fg: string, bg: string): number` (hex `#rrggbb` in; WCAG 2.1 ratio out), `readTokens(css: string): Record<string, string>` (parses `--name: #hex;` pairs). CSS vars `--attention`, `--font`, `--mono` (with the new families first in the stack).

- [ ] **Step 1: Write the failing test** `src/styles/contrast.test.ts`

```ts
import css from "./tokens.css?raw";
import { contrastRatio, readTokens } from "./contrast";

it("computes WCAG ratios", () => {
  expect(contrastRatio("#ffffff", "#000000")).toBeCloseTo(21, 1);
  expect(contrastRatio("#777777", "#ffffff")).toBeCloseTo(4.48, 2);
});
it("keeps text tokens >= 4.5:1 and control borders >= 3:1 on both surfaces", () => {
  const t = readTokens(css);
  for (const bg of ["--surface", "--surface-2"]) {
    for (const fg of ["--text", "--muted", "--faint", "--accent", "--ok", "--warn", "--bad", "--info", "--attention"])
      expect(contrastRatio(t[fg]!, t[bg]!), `${fg} on ${bg}`).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(t["--control-border"]!, t[bg]!)).toBeGreaterThanOrEqual(3);
  }
});
```

- [ ] **Step 2: Run it.** `npx vitest run src/styles/contrast.test.ts`. Expected: FAIL (module `./contrast` not found).
- [ ] **Step 3: Implement `contrast.ts`** using the WCAG relative-luminance formula (sRGB channel `c <= 0.04045 ? c/12.92 : ((c+0.055)/1.055)^2.4`).
- [ ] **Step 4: Update `tokens.css`** with the palette in "Design direction", and add `--attention`. Then: `--font: "Atkinson Hyperlegible Next", ui-sans-serif, system-ui, sans-serif;` and `--mono: "Atkinson Hyperlegible Mono", ui-monospace, monospace;`. Run the test. If a token fails, raise only that token and run again until it passes.
- [ ] **Step 5: Install the dependencies.** `npm install @fontsource/atkinson-hyperlegible-next@^5.3.0 @fontsource/atkinson-hyperlegible-mono@^5.3.0 recharts@^3.11.3`. Recharts is installed here so that one ADR covers all three. Then add `import "@fontsource/atkinson-hyperlegible-next/400.css"`, `…/600.css` and `import "@fontsource/atkinson-hyperlegible-mono/400.css"` to `main.tsx`, above the `styles.css` import.
- [ ] **Step 6: Change the base rules in `styles.css`.** Body font `var(--font)`. `h1` letter-spacing `-0.015em`. `code, .mono` font size 12.5px stays. Add `.num, td.num, .figure-value { font-variant-numeric: tabular-nums; }`.
- [ ] **Step 7: Run the build.** `npm run build`. Expected: success, with `.woff2` files emitted in `dist/assets` (`ls dist/assets/*.woff2` lists at least 3).
- [ ] **Step 8: Write the docs.** In §6.2, the new token table with measured ratios (print them from a one-off `vitest` log). In §6.3, the fonts decision. In §12 item 1, mark it decided on 2026-12-01. Add **ADR-061 "UI clarity: self-hosted Atkinson fonts, Recharts chart kit, regrouped navigation"** to `DECISIONS.md`, status `Proposed`, giving the owner answers as context.
- [ ] **Step 9: Run all checks.** `npm run typecheck && npm run lint && npm test`. All green.
- [ ] **Step 10: Commit.** `git commit -m "Lift the dark palette and self-host Atkinson fonts so addresses read unambiguously, with a contrast test guarding every token"`

### Task 2: Chart kit (`src/charts/`)

**Files:**
- Create: `frontend/src/charts/StackedBar.tsx`, `frontend/src/charts/BarChart.tsx`, `frontend/src/charts/index.ts`, `frontend/src/charts/charts.test.tsx`
- Modify: `frontend/src/styles.css` (append a `/* charts */` section), `frontend/eslint.config.js`, `frontend/src/test/setup.ts` (a `ResizeObserver` stub if one is missing)

**Interfaces:**
- Produces:
  - `type Segment = { key: string; label: string; value: number | null; tone: Tone }`, where `Tone` comes from `components/ui`.
  - `StackedBar({ label, segments, unit }: { label: string; segments: Segment[]; unit?: string }): JSX.Element`. This is one horizontal 100% bar, a legend with numbers, and a visually hidden `<table aria-label={label}>`.
  - `BarChart({ label, bars, unit }: { label: string; bars: Segment[]; unit?: string }): JSX.Element`. These are vertical bars per category, with the same hidden table.
  - Both are re-exported from `src/charts/index.ts`.

- [ ] **Step 1: Write the failing tests** `charts.test.tsx`

```tsx
it("exposes values as a table", () => {
  render(<StackedBar label="Providers by state" segments={[
    { key: "healthy", label: "Healthy", value: 3, tone: "ok" },
    { key: "unavailable", label: "Unavailable", value: 1, tone: "bad" }]} />);
  const table = screen.getByRole("table", { name: "Providers by state" });
  expect(within(table).getByRole("row", { name: /Healthy 3/ })).toBeInTheDocument();
  expect(within(table).getByRole("row", { name: /Unavailable 1/ })).toBeInTheDocument();
});
it("shows empty text when total is 0", () => {
  render(<StackedBar label="Runs" segments={[{ key: "ok", label: "Completed", value: 0, tone: "ok" }]} />);
  expect(screen.getByText("No data yet")).toBeInTheDocument();
});
it("never draws a null value as zero", () => {
  render(<StackedBar label="Verification" segments={[
    { key: "c", label: "Corroborated", value: 5, tone: "ok" },
    { key: "x", label: "Conflicted", value: null, tone: "bad" }]} />);
  expect(within(screen.getByRole("table")).getByRole("row", { name: /Conflicted Not retrieved/ })).toBeInTheDocument();
});
it("hides the SVG from assistive tech", () => {
  const { container } = render(<BarChart label="Runs by status" bars={[{ key: "a", label: "Completed", value: 2, tone: "ok" }]} />);
  expect(container.querySelector("[data-chart]")).toHaveAttribute("aria-hidden", "true");
});
```

- [ ] **Step 2: Run them.** `npx vitest run src/charts`. Expected: FAIL (module not found).
- [ ] **Step 3: Implement both components.** Recharts sits inside a `<div data-chart aria-hidden="true">`. Give it a fixed height (StackedBar 14 px, BarChart 160 px) and a `ResponsiveContainer width="100%"`. Colour comes from `className={`chart-${tone}`}` on each `Cell`/`Bar`, with CSS `.chart-ok { fill: var(--ok) }` and so on. SVG presentation attributes do not resolve `var()`, so don't pass `fill="var(--x)"`. Null segments are left out of the drawing but kept in the legend and the table as "Not retrieved". If the total of the non-null values is 0, render `<p className="muted">No data yet</p>` in place of the SVG and keep the table. Read reduced motion with `useMediaQuery("(prefers-reduced-motion: reduce)")` and pass `isAnimationActive={!reduced}`.
- [ ] **Step 4: Add the ESLint restriction.** For `src/**` except `src/charts/**`, add `no-restricted-imports: ["error", { paths: [{ name: "recharts", message: "Import charts from src/charts" }] }]`.
- [ ] **Step 5: Run the tests and lint.** `npx vitest run src/charts && npm run lint`. Expected: PASS.
- [ ] **Step 6: Commit.** `git commit -m "Add a small chart kit over Recharts so pages show proportions as bars with an accessible table, and missing values never draw as zero"`

### Task 3: Figure list and quieter shared components

**Files:**
- Modify: `frontend/src/components/ui.tsx`, `frontend/src/styles.css` (`.stats`, `.stat*`, `.placeholder-tag`, `.panel`, `th`)
- Test: `frontend/src/components/data.test.tsx` (append)

**Interfaces:**
- Produces: `Figures({ label, items }: { label: string; items: { label: string; value: number | null; hint?: string }[] }): JSX.Element`. This renders `<dl className="figures" aria-label={label}>`, with each row as label (left) and `fmtInt(value)` (right, tabular). A null value shows `hint` if one is given, otherwise "Not retrieved". A non-null value shows `hint` under the number in `--muted`.
- `Stat` keeps its signature, so the pages that use it don't change. `.stats` becomes `grid-template-columns: repeat(auto-fit, minmax(160px, 1fr))` in place of the fixed 7 columns, and the per-breakpoint `nth-child` rules are removed.

- [ ] **Step 1: Write the failing tests**

```tsx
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
```

The `.placeholder-tag` change (removing uppercase, mono and letter-spacing) is CSS only. Task 10's layout run checks the case of headings and tags.

- [ ] **Step 2: Run them.** `npx vitest run src/components/data.test.tsx`. Expected: FAIL (`Figures` not exported).
- [ ] **Step 3: Implement.** Add `Figures` to `ui.tsx`. The CSS for `.figures` is a two-column grid with a 1 px `--line` between rows. Make `.placeholder-tag` sentence case in the text font. Raise `.panel` padding to `var(--s4) var(--s5)` at ≥ 900 px. `th` gets `position: sticky; top: 0` inside `.table-wrap`.
- [ ] **Step 4: Run all tests.** `npm test`. Expected: all pass. Pages that use `Stat` still render.
- [ ] **Step 5: Commit.** `git commit -m "Replace fixed seven-column stat strips with a wrapping grid and add a figure list, so counts read as labelled rows instead of isolated tiles"`

### Task 4: DataTable sorting

**Files:**
- Modify: `frontend/src/components/DataTable.tsx`
- Test: `frontend/src/components/data.test.tsx` (append)

**Interfaces:**
- Produces: `Column<T>` gains an optional `sortValue?: (row: T) => string | number | null`. `DataTable` gains an optional `initialSort?: { key: string; dir: "asc" | "desc" }`. Only columns with `sortValue` get a header button. Nulls always sort last.

- [ ] **Step 1: Write the failing tests**

```tsx
it("sorts by a column and announces it with aria-sort", async () => {
  const user = userEvent.setup();
  render(<DataTable caption="T" rowKey={(r) => r.id} rows={[{ id: "a", n: 2 }, { id: "b", n: null }, { id: "c", n: 9 }]}
    columns={[{ key: "id", header: "Id", priority: 1, render: (r) => r.id },
              { key: "n", header: "N", priority: 2, numeric: true, render: (r) => r.n ?? "—", sortValue: (r) => r.n }]} />);
  await user.click(screen.getByRole("button", { name: "N" }));
  expect(screen.getByRole("columnheader", { name: "N" })).toHaveAttribute("aria-sort", "ascending");
  expect(screen.getAllByRole("row").slice(1).map((r) => r.cells[0]!.textContent)).toEqual(["a", "c", "b"]);
  await user.click(screen.getByRole("button", { name: "N" }));
  expect(screen.getAllByRole("row").slice(1).map((r) => r.cells[0]!.textContent)).toEqual(["c", "a", "b"]);
});
```

- [ ] **Step 2: Run it.** Expected: FAIL (no button named "N").
- [ ] **Step 3: Implement.** Use a stable sort on a copy of `rows`. Clicking the active column toggles the direction, and clicking another column starts ascending. The narrow card view uses the same sorted order.
- [ ] **Step 4: Run it.** Expected: PASS. Existing DataTable tests still pass.
- [ ] **Step 5: Commit.** `git commit -m "Let DataTable columns sort with aria-sort and nulls last, so long registries can be scanned by the column that matters"`

### Task 5: Attention rules (`deriveAttention`)

**Files:**
- Create: `frontend/src/lib/attention.ts`, `frontend/src/lib/attention.test.ts`

**Interfaces:**
- Consumes: `DashboardSummary` and `Health` from `api/types`.
- Produces:
  ```ts
  type AttentionItem = { id: string; tone: "bad" | "warn" | "info"; text: string; to: string; action: string };
  function deriveAttention(input: { summary: DashboardSummary; health: Health | null; unreadAlerts: number | null }): AttentionItem[];
  ```
  The output is sorted bad, then warn, then info, keeping rule order inside each tone.

**Rules** (exact copy; `n` is formatted with `fmtInt`, and the plural is `s` unless n = 1):

| id | When | tone | text | to | action |
|---|---|---|---|---|---|
| `db` | `health.database !== "ok"` | bad | `Database unavailable` | `/system` | `System` |
| `writes` | `health.storage_writes === "refused"` | bad | `Storage writes refused` | `/system` | `System` |
| `no-rpc` | `providers.rpc_providers > 0 && providers.healthy === 0` | bad | `No healthy RPC provider` | `/providers` | `Providers` |
| `unavailable` | `providers.unavailable > 0` | bad | `{n} provider{s} unavailable` | `/providers` | `Providers` |
| `degraded` | `providers.degraded > 0` | warn | `{n} provider{s} degraded` | `/providers` | `Providers` |
| `chain-{id}` | a chain with `configured && !connected` | warn | `{Chain label}: configured, not connected` | `/chains` | `Chains` |
| `runs` | `(runs_by_status.partial ?? 0) + (runs_by_status.failed ?? 0) > 0` | warn | `{n} ingestion run{s} ended partial or failed` | `/system` | `System` |
| `alerts` | `unreadAlerts !== null && unreadAlerts > 0` | info | `{n} unread alert{s}` | `/alerts` | `Alerts` |

- [ ] **Step 1: Write the failing tests.** One test per rule (fires, and stays quiet at the boundary). Plus:

```ts
it("skips rules whose input is null", () => {
  expect(deriveAttention({ summary: base(), health: null, unreadAlerts: null })).toEqual([]);
});
it("orders bad before warn before info", () => {
  const out = deriveAttention({ summary: base({ providers: { ...p, degraded: 1, unavailable: 2 } }), health: okHealth, unreadAlerts: 3 });
  expect(out.map((i) => i.id)).toEqual(["unavailable", "degraded", "alerts"]);
  expect(out[0]!.text).toBe("2 providers unavailable");
  expect(out[2]!.text).toBe("3 unread alerts");
});
it("uses the singular for one", () => {
  expect(deriveAttention({ summary: base(), health: okHealth, unreadAlerts: 1 })[0]!.text).toBe("1 unread alert");
});
```

`base(overrides)` builds a quiet `DashboardSummary` with every chain connected, `healthy: 1` and empty `runs_by_status`.

- [ ] **Step 2: Run them.** `npx vitest run src/lib/attention.test.ts`. Expected: FAIL.
- [ ] **Step 3: Implement** `deriveAttention`, using `chainLabel` from `lib/address`.
- [ ] **Step 4: Run them.** Expected: PASS. Then run a mutation check by hand: delete the `unreadAlerts !== null` guard and confirm "skips rules whose input is null" fails. Restore the guard.
- [ ] **Step 5: Commit.** `git commit -m "Derive a ranked attention list from stored health, provider, chain, run and alert state, skipping anything not retrieved"`

### Task 6: Overview rebuilt

**Files:**
- Modify: `frontend/src/pages/Overview.tsx` (keep the exports `chainTone` and `chainStateLabel`, which `Chains.tsx` imports), `frontend/src/styles.css` (append `/* overview */`)
- Test: create `frontend/src/pages/overview.test.tsx`; adjust `src/App.test.tsx` only where it asserts removed Overview copy

**Interfaces:**
- Consumes: `deriveAttention` (Task 5), `Figures` (Task 3), `StackedBar` and `BarChart` (Task 2), and `api.alerts({ unread: true, limit: 1 })` for `unread`.
- Produces: the page layout from "Design direction". Region headings (`h2`): `Needs attention`, one per chain using `chainLabel`, `System`, `Data held`, `Verification`, `Providers by state`, `Ingestion runs`, `Recent findings`, `Recent activity`.

- [ ] **Step 1: Write the failing tests** in `overview.test.tsx`, using `installFakeBackend` and `renderAt("/")` the same way `App.test.tsx` does:
  - `lists attention items with links`: give the fake backend a summary with `providers.unavailable: 2`. Expect `within(region "Needs attention")` to have the text `2 providers unavailable` and a link named `Providers` with `href="/providers"`.
  - `says when nothing needs attention`: with a quiet summary, expect the text `Nothing needs attention.`
  - `renders attention when intel fails`: make `/intel/status` return 500. The attention region still renders, and the Verification region shows `ErrorState` with Retry.
  - `shows data held as figures`: expect `getByLabelText("Data held")` to contain `Transactions` and the fake count.
  - `charts providers by state`: expect `getByRole("table", { name: "Providers by state" })` to have a row `/Healthy/`.
  - `keeps the empty-ingest notice`: when `transactions_stored === 0`, the notice with "Retrieve recent activity" is still shown.
- [ ] **Step 2: Run them.** `npx vitest run src/pages/overview.test.tsx`. Expected: FAIL.
- [ ] **Step 3: Implement.** The attention region is a `<section aria-labelledby>`. Each item is an `<li className="attention-row attention-{tone}">` with the text and a `<Link>` named `item.action`. While summary or health is loading, show `Loading label="Checking what needs attention…"`. Chain bands reuse the current chain fields but show only head, tx stored and last retrieval. The full detail stays on Chains. Verification segments are corroborated (ok), unverified (idle), conflicted (warn) and invalidated (bad). Provider segments are healthy, degraded, unavailable, untested and disabled. Runs bars come from `Object.entries(runs_by_status)`. CSS: `.attention` gets `border-left: 4px solid var(--attention)`, and its rows use `--fs-lg` with `overflow-wrap: anywhere`. Bands use `.grid-3` on wide screens and collapse to one column at 820 px.
- [ ] **Step 4: Run all tests.** `npm test`. Expected: all pass. Update any older assertion on removed tile labels (such as "Healthy RPC providers") so it points at the new figure or chart text, and say so in the commit body.
- [ ] **Step 5: Look at it.** `npm run dev` against the fake or local backend, then screenshot `/` at 1360×900 and 412×915 (Playwright MCP or `node e2e/layout.mjs http://127.0.0.1:5173 --shots ../var/shots`). Check that the attention list reads first and no band overflows. Fix what you see before committing.
- [ ] **Step 6: Commit.** `git commit -m "Rebuild Overview around what needs attention, with figures and proportion bars in place of fourteen isolated tiles"`

### Task 7: Navigation regrouped and sidebar restyled

**Files:**
- Modify: `frontend/src/components/shell.tsx:16-70` (`NAV_GROUPS`), `frontend/src/styles.css` (sidebar section)
- Modify: `frontend/src/App.test.tsx:164-174`
- Modify: `docs/FRONTEND_ARCHITECTURE.md` §2.1

**Interfaces:**
- Produces: `NAV_GROUPS` (every group labelled, at most 5 links; same `to` and `heading` values as today):

| Group | Links (label) |
|---|---|
| Monitor | Overview, Alerts, Chains, Providers, Coverage |
| Explore | Wallets, Flows, Graph, Clusters, Explorer |
| Intelligence | Signals, Research, Opportunities, Attribution, Strategies |
| Cases | Investigations, Case Workbench, Watchlists |
| Data | Data sources, Web feeds, Models, Curation |
| Admin | System, Setup, Settings |

- [ ] **Step 1: Change the failing test.** Replace the test "groups the navigation…" with one asserting `NAV_GROUPS.map((g) => g.label)` equals `["Monitor","Explore","Intelligence","Cases","Data","Admin"]`. It should also assert that every group has ≤ 5 items, that `NAV.map((n) => n.to).sort()` equals the current 25 routes sorted (copy that list into the test now, before editing), and that the Monitor list's link texts are `["Overview","Alerts","Chains","Providers","Coverage"]`.
- [ ] **Step 2: Run it.** `npx vitest run src/App.test.tsx`. Expected: FAIL on the group labels.
- [ ] **Step 3: Implement.** Edit `NAV_GROUPS`, then remove the unlabelled-group branch (`aria-label: "Other"`) since every group now has a label. Restyle the sidebar: group label 12/600 `--muted` in sentence case; active link `--surface-2` with a 2 px `--accent` inset (kept); 4 px more space between groups; brand mark without the gradient (a solid `--accent` square with a 1 px `--line-2` border, keeping to "no gradients", §6.3).
- [ ] **Step 4: Run all tests.** `npm test`. Expected: all pass, including the alerts badge tests (`alerts.test.tsx:121-129`).
- [ ] **Step 5: Update the docs.** In §2.1, add the new table and "regrouped 2026-12-01, ADR-061 Proposed".
- [ ] **Step 6: Commit.** `git commit -m "Regroup navigation into six labelled groups of at most five links, so the owner finds pages without scanning a nine-item list"`

### Task 8: Chains and Providers on the kit

**Files:**
- Modify: `frontend/src/pages/Chains.tsx`, `frontend/src/pages/Providers.tsx`
- Test: `frontend/src/pages/providers.test.tsx`, `frontend/src/pages/stage3.test.tsx` or the chain tests (append or adjust)

**Interfaces:**
- Consumes: `StackedBar` (Task 2), `DataTable` with `sortValue` (Task 4).
- Produces: no new exports.

- [ ] **Step 1: Write the failing tests.**
  - `providers.test.tsx`: `shows providers by state above the registry`. Expect `getByRole("table", { name: "Providers by state" })` to appear before the table named `Provider registry`. Use `compareDocumentPosition`.
  - `providers.test.tsx`: `sorts the registry by last success`. Click the button `Last success` and expect `aria-sort="ascending"`.
  - Chains: `groups chain facts`. Expect two `dl` lists labelled `Network and head` and `Connection`. Expect the Adapter and Connected yes/no pills to be replaced by one status line, `chainStateLabel(c)`. Expect the text `Yes` to be absent.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Providers: count `lifecycle` over `providers.data` for the StackedBar. Turn the registry table into `DataTable` with these columns: Provider (priority 1, `sortValue` id), Chain (2), Status (2, `sortValue` lifecycle), Configuration (3), Last success (2, `sortValue` the timestamp or null), and actions (2). Keep `ProviderRow`'s button behaviour by moving it into a column `render`. Keep `aria-label` "Provider registry" as the DataTable caption. Chains: split the one `kv` into the two labelled lists above, and keep the fetch button and error.
- [ ] **Step 4: Run all tests.** `npm test`. Expected: all pass.
- [ ] **Step 5: Commit.** `git commit -m "Show provider states as one bar above a sortable registry and split chain facts into two short lists"`

### Task 9: Coverage and Wallets on the kit

**Files:**
- Modify: `frontend/src/pages/Coverage.tsx:130-260`, `frontend/src/pages/Wallets.tsx:60-135`
- Test: `frontend/src/pages/coverage.test.tsx`, `frontend/src/App.test.tsx` or `wallet/*.test.tsx` (append)

**Interfaces:**
- Consumes: `Figures`, `DataTable` with `sortValue`.

- [ ] **Step 1: Write the failing tests.**
  - Coverage: `puts collector position first and folds reference sections`. Expect `getByLabelText("Ethereum collector position")` to be a `.figures` list (cursor, head, lag). Expect "Limits per run", "Not covered" and "Recognised programs" to sit inside `<details>` elements, closed by default (`not.toHaveAttribute("open")`). Expect "Coverage gaps" to stay open, and when there are gaps, its summary text includes the count (`Coverage gaps (2)`).
  - Wallets: `sorts stored wallets by transactions`. Click the button `Transactions` and expect `aria-sort`, and the first data row to be the wallet with the most transactions.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Coverage: cursor, head and lag go through `Figures`. Their null copy stays as today ("Not started: the cursor is not set", "not retrieved" and "unknown (no run recorded)"). To do that, pass the string as `hint` with `value: null` (Task 3 already covers this). Wrap the three reference sections in `<details><summary>`. Wallets: turn the stored-wallets table into `DataTable` with these columns: Address (priority 1, link, mono), Chain (2), Transactions (2, numeric, `sortValue`), Transfers (2, numeric, `sortValue`) and Last observed (2, `sortValue`). `initialSort` is Last observed, descending.
- [ ] **Step 4: Run all tests.** `npm test`. Expected: all pass.
- [ ] **Step 5: Commit.** `git commit -m "Lead Coverage with the collector position and fold reference lists, and make stored wallets sortable"`

### Task 10: Whole-app verification, state docs, push

**Files:**
- Modify: `frontend/e2e/smoke.mjs` (a CSP console check), `CURRENT_STATE.md`, `IMPLEMENTATION_LOG.md`

- [ ] **Step 1: Add a CSP check to `e2e/smoke.mjs`.** Collect `page.on("console")` messages that match `/Content Security Policy/` while visiting `/`, `/providers` and `/coverage`, and fail if there is any.
- [ ] **Step 2: Run it on a production build.** `npm run build && npx vite preview --port 4173 &`, then `node e2e/smoke.mjs http://127.0.0.1:4173`. Expected: no CSP messages and all checks pass. Stop the preview.
- [ ] **Step 3: Check the layout.** `node e2e/layout.mjs http://127.0.0.1:5173 --shots ../var/shots` (dev server). Expected: no overflow, target or heading-case failures on any route. Read the Overview, Providers and Coverage screenshots at both sizes, and fix anything off before you go on.
- [ ] **Step 4: Run the full checks and record their output.** `npm run typecheck`, `npm run lint` and `npm test` (twice, because of the known flake history). Also `uv run ruff check . && uv run pytest -q` from the repo root, as a sanity check that nothing in the backend changed. Paste the real counts into `IMPLEMENTATION_LOG.md`.
- [ ] **Step 5: Update `CURRENT_STATE.md`** with a "UI clarity, 2026-12-01 (ADR-061, Proposed)" entry: what changed, the new dependencies and their sizes (`du -sh dist/assets`), the pages rebuilt, and the pages that still only inherit CSS.
- [ ] **Step 6: Commit and push.** First run `git status` and `git diff --stat`. Then `git commit -m "Record UI clarity work and its checks"` and `git fetch origin && git status -sb`. If the branch isn't behind, `git push origin claude/modest-fermi-0yklvj`. Report each commit and the push.
