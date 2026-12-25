import { Bar, BarChart as RBarChart, ResponsiveContainer, XAxis, YAxis } from "recharts";
import { useMediaQuery } from "../lib/useMediaQuery";
import { CHART_WIDTH_FALLBACK, DataTable, Legend, total, type Segment } from "./shared";

const HEIGHT = 14;

export function StackedBar({ label, segments, unit }: { label: string; segments: Segment[]; unit?: string | undefined }) {
  const reduced = useMediaQuery("(prefers-reduced-motion: reduce)");
  const drawn = segments.filter((s) => s.value !== null && s.value > 0);
  const empty = total(segments) === 0;
  const row: Record<string, number> = {};
  for (const s of drawn) row[s.key] = s.value as number;
  return (
    <div className="chart">
      {empty ? (
        <p className="muted">No data yet</p>
      ) : (
        <div data-chart aria-hidden="true" className="chart-stacked">
          <ResponsiveContainer width="100%" height={HEIGHT} initialDimension={{ width: CHART_WIDTH_FALLBACK, height: HEIGHT }}>
            <RBarChart accessibilityLayer={false} data={[row]} layout="vertical" stackOffset="expand" margin={{ top: 0, right: 0, bottom: 0, left: 0 }}>
              <XAxis type="number" hide domain={[0, 1]} />
              <YAxis type="category" hide />
              {drawn.map((s) => (
                <Bar key={s.key} dataKey={s.key} stackId="s" className={`chart-${s.tone}`} isAnimationActive={!reduced} />
              ))}
            </RBarChart>
          </ResponsiveContainer>
        </div>
      )}
      <Legend items={segments} unit={unit} />
      <DataTable label={label} items={segments} unit={unit} />
    </div>
  );
}
