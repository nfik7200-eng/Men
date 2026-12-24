import { useMemo, useState, type ReactNode } from "react";
import { NARROW, useMediaQuery } from "../lib/useMediaQuery";

export type Column<T> = {
  key: string;
  header: string;
  render: (row: T) => ReactNode;
  /** 1 = card title on narrow screens; 2 = shown in the card; 3 = shown under "More" */
  priority: 1 | 2 | 3;
  numeric?: boolean;
  /** Makes the column sortable. null means missing and always sorts last. */
  sortValue?: (row: T) => string | number | null;
};

type Sort = { key: string; dir: "asc" | "desc" };

function compareValues(a: string | number, b: string | number): number {
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b));
}

/** A table on wide screens, a list of cards below 600 px. Never an empty table. */
export function DataTable<T>({ caption, rows, columns, rowKey, empty = "Nothing to show.", initialSort }: {
  caption: string;
  rows: T[];
  columns: Column<T>[];
  rowKey: (row: T) => string;
  empty?: ReactNode;
  initialSort?: Sort;
}) {
  const narrow = useMediaQuery(NARROW);
  const [sort, setSort] = useState<Sort | null>(initialSort ?? null);
  const sorted = useMemo(() => {
    const sortValue = sort ? columns.find((c) => c.key === sort.key)?.sortValue : undefined;
    if (!sort || !sortValue) return rows;
    const sign = sort.dir === "asc" ? 1 : -1;
    // Array.prototype.sort is stable; nulls stay last in both directions.
    return [...rows].sort((x, y) => {
      const a = sortValue(x);
      const b = sortValue(y);
      if (a === null || b === null) return a === b ? 0 : a === null ? 1 : -1;
      return sign * compareValues(a, b);
    });
  }, [rows, columns, sort]);
  const toggle = (key: string) =>
    setSort((cur) => (cur?.key === key ? { key, dir: cur.dir === "asc" ? "desc" : "asc" } : { key, dir: "asc" }));
  if (rows.length === 0) return <p className="muted">{empty}</p>;
  if (narrow) {
    const title = columns.find((c) => c.priority === 1) ?? columns[0];
    const body = columns.filter((c) => c !== title && c.priority === 2);
    const more = columns.filter((c) => c !== title && c.priority === 3);
    return (
      <ul className="data-cards" aria-label={caption}>
        {sorted.map((row) => (
          <li key={rowKey(row)} className="data-card">
            <h3 className="data-card-title">{title ? title.render(row) : null}</h3>
            <dl className="kv">
              {body.map((c) => (
                <Pair key={c.key} label={c.header} value={c.render(row)} />
              ))}
            </dl>
            {more.length ? (
              <details>
                <summary>More</summary>
                <dl className="kv">
                  {more.map((c) => (
                    <Pair key={c.key} label={c.header} value={c.render(row)} />
                  ))}
                </dl>
              </details>
            ) : null}
          </li>
        ))}
      </ul>
    );
  }
  return (
    <div className="table-wrap">
      <table>
        <caption className="visually-hidden">{caption}</caption>
        <thead>
          <tr>
            {columns.map((c) => (
              <th
                key={c.key}
                scope="col"
                className={c.numeric ? "num" : undefined}
                aria-sort={sort?.key === c.key && c.sortValue ? (sort.dir === "asc" ? "ascending" : "descending") : undefined}
              >
                {c.sortValue ? (
                  <button type="button" className="sort-button" onClick={() => toggle(c.key)}>
                    {c.header}
                    <span aria-hidden="true" className="sort-mark">
                      {sort?.key === c.key ? (sort.dir === "asc" ? "▲" : "▼") : "↕"}
                    </span>
                  </button>
                ) : (
                  c.header
                )}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {sorted.map((row) => (
            <tr key={rowKey(row)}>
              {columns.map((c) => (
                <td key={c.key} className={c.numeric ? "num" : undefined}>
                  {c.render(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Pair({ label, value }: { label: string; value: ReactNode }) {
  return (
    <>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </>
  );
}
