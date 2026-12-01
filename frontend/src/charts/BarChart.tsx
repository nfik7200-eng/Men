import { Bar, BarChart as RBarChart, Cell, ResponsiveContainer, XAxis, YAxis } from "recharts";
import { useMediaQuery } from "../lib/useMediaQuery";
import { CHART_WIDTH_FALLBACK, DataTable, Legend, total, type Segment } from "./shared";

const HEIGHT = 160;

export function BarChart({ label, bars, unit }: { label: string; bars: Segment[]; unit?: string | undefined }) {
  const reduced = useMediaQuery("(prefers-reduced-motion: reduce)");
  const drawn = bars.filter((b) => b.value !== null);
  const empty = total(bars) === 0;
  return (
    <div className="chart">
      {empty ? (
        <p className="muted">No data yet</p>
      ) : (
        <div data-chart aria-hidden="true" className="chart-bars">
          <ResponsiveContainer width="100%" height={HEIGHT} initialDimension={{ width: CHART_WIDTH_FALLBACK, height: HEIGHT }}>
            <RBarChart accessibilityLayer={false} data={drawn} margin={{ top: 4, right: 0, bottom: 0, left: 0 }}>
              <XAxis dataKey="label" tickLine={false} axisLine={false} className="chart-axis" />
              <YAxis hide allowDecimals={false} />
              <Bar dataKey="value" isAnimationActive={!reduced}>
                {drawn.map((b) => (
                  <Cell key={b.key} className={`chart-${b.tone}`} />
                ))}
              </Bar>
            </RBarChart>
          </ResponsiveContainer>
        </div>
      )}
      <Legend items={bars} unit={unit} />
      <DataTable label={label} items={bars} unit={unit} />
    </div>
  );
}
