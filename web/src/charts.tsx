/** The two charts on the overview page. */

import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  type TooltipContentProps,
  XAxis,
  YAxis,
} from "recharts";
import type { Point } from "./api";
import { count, fullMoment, ms } from "./format";

const HEIGHT = 220;
const AXIS = { stroke: "var(--color-line)", tick: { fill: "var(--color-muted)", fontSize: 13 } };
const MARGIN = { top: 8, right: 8, bottom: 0, left: 0 };

type Series = { key: "p50" | "p95" | "fine" | "errors"; name: string; color: string };

const LATENCY: Series[] = [
  { key: "p95", name: "p95", color: "var(--color-p95)" },
  { key: "p50", name: "p50", color: "var(--color-p50)" },
];
const REQUESTS: Series[] = [
  { key: "fine", name: "Answered or refused", color: "var(--color-p50)" },
  { key: "errors", name: "Failed", color: "var(--color-failed)" },
];

/** Hours for a day or less, and dates for a week. */
function tickLabels(points: Point[]): (iso: string) => string {
  const span = Date.parse(points.at(-1)?.at ?? "") - Date.parse(points[0]?.at ?? "");
  const options: Intl.DateTimeFormatOptions =
    span > 2 * 24 * 3600 * 1000
      ? { day: "numeric", month: "short" }
      : { hour: "2-digit", minute: "2-digit", hour12: false };
  const format = new Intl.DateTimeFormat("en-IN", options);
  return (iso) => format.format(new Date(iso));
}

/** Names and colours of the lines or bars. */
function Legend({ series }: { series: Series[] }) {
  return (
    <ul className="flex gap-4 text-sm text-muted">
      {series.map(({ key, name, color }) => (
        <li key={key} className="flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-xs" style={{ background: color }} />
          {name}
        </li>
      ))}
    </ul>
  );
}

/** The box beside the pointer. */
function Hint(props: TooltipContentProps & { series: Series[]; format: (value: number) => string }) {
  const point = props.payload?.[0]?.payload;
  if (!props.active || !point) return null;
  return (
    <div className="rounded-md border border-line bg-white px-3 py-2 text-sm tabular-nums">
      <p className="mb-1 text-muted">{fullMoment(point.at)}</p>
      {props.series.map(({ key, name, color }) => (
        <p key={key} className="flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-xs" style={{ background: color }} />
          <span className="grow pr-4">{name}</span>
          {point[key] === null ? "–" : props.format(point[key])}
        </p>
      ))}
    </div>
  );
}

/** Title, legend and frame of a chart. */
function Chart(props: { title: string; series: Series[]; children: React.ReactElement }) {
  return (
    <section className="min-w-0">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-x-4">
        <h2>{props.title}</h2>
        <Legend series={props.series} />
      </div>
      <ResponsiveContainer width="100%" height={HEIGHT}>
        {props.children}
      </ResponsiveContainer>
    </section>
  );
}

/** p50 and p95 of the total time. A gap means that nothing was answered. */
export function LatencyChart({ points }: { points: Point[] }) {
  // With little traffic most points have no neighbour, and a line without a neighbour is invisible.
  const sparse = points.filter((point) => point.p50 !== null).length < points.length / 2;
  return (
    <Chart title="Time to the full answer" series={LATENCY}>
      <LineChart data={points} margin={MARGIN}>
        <CartesianGrid vertical={false} stroke="var(--color-line)" />
        <XAxis dataKey="at" tickFormatter={tickLabels(points)} minTickGap={48} {...AXIS} />
        <YAxis width={64} tickFormatter={ms} axisLine={false} tickLine={false} {...AXIS} />
        <Tooltip content={(props) => <Hint {...props} series={LATENCY} format={ms} />} />
        {LATENCY.map(({ key, color }) => (
          <Line
            key={key}
            dataKey={key}
            stroke={color}
            strokeWidth={2}
            dot={sparse && { r: 2.5, fill: color, strokeWidth: 0 }}
            isAnimationActive={false}
          />
        ))}
      </LineChart>
    </Chart>
  );
}

/** Requests over time, with the failed ones on top. */
export function RequestChart({ points }: { points: Point[] }) {
  const data = points.map((point) => ({
    ...point,
    fine: (point.requests ?? 0) - (point.errors ?? 0),
  }));
  return (
    <Chart title="Requests" series={REQUESTS}>
      <BarChart data={data} margin={MARGIN} barCategoryGap={1}>
        <CartesianGrid vertical={false} stroke="var(--color-line)" />
        <XAxis dataKey="at" tickFormatter={tickLabels(points)} minTickGap={48} {...AXIS} />
        <YAxis width={48} allowDecimals={false} axisLine={false} tickLine={false} {...AXIS} />
        <Tooltip
          cursor={{ fill: "var(--color-wash)" }}
          content={(props) => <Hint {...props} series={REQUESTS} format={count} />}
        />
        {REQUESTS.map(({ key, color }) => (
          <Bar
            key={key}
            dataKey={key}
            stackId="all"
            fill={color}
            maxBarSize={24}
            isAnimationActive={false}
          />
        ))}
      </BarChart>
    </Chart>
  );
}
