import type { Tone } from "../components/ui";
import { fmtInt } from "../lib/format";

export type Segment = { key: string; label: string; value: number | null; tone: Tone };

export const CHART_WIDTH_FALLBACK = 320;

export const shown = (v: number | null, unit?: string): string =>
  v === null ? "Not retrieved" : unit ? `${fmtInt(v)} ${unit}` : fmtInt(v);

export const total = (items: Segment[]): number => items.reduce((sum, s) => sum + (s.value ?? 0), 0);

export function Legend({ items, unit }: { items: Segment[]; unit?: string | undefined }) {
  return (
    <ul className="chart-legend">
      {items.map((s) => (
        <li key={s.key}>
          <span className={`chart-swatch chart-bg-${s.tone}`} aria-hidden="true" />
          <span>{s.label}</span> <strong>{shown(s.value, unit)}</strong>
        </li>
      ))}
    </ul>
  );
}

export function DataTable({ label, items, unit }: { label: string; items: Segment[]; unit?: string | undefined }) {
  return (
    <table className="visually-hidden" aria-label={label}>
      <tbody>
        {items.map((s) => (
          <tr key={s.key}>
            <th scope="row">{s.label}</th>
            <td>{shown(s.value, unit)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
