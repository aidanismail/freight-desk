import { useEffect, useRef, useState } from "react";
import type { ForwardHire, ForwardPoint, ForwardQuote } from "../../api/client";
import { fmt } from "../../lib/number-format";

const monthLabel = new Intl.DateTimeFormat("id-ID", { month: "short", year: "2-digit", timeZone: "UTC" });
const checkLabel = new Intl.DateTimeFormat("id-ID", {
  day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Jakarta",
});

const providers = { braemar: "Braemar", ifchor: "IFCHOR", freightx: "FreightX" };
const metrics = [
  { field: "freight_usd_mt", title: "Freight berdasarkan FFA", label: "Freight", unit: "USD/MT", axisDecimals: 2 },
  { field: "usd_day", title: "Hire Rate berdasarkan FFA", label: "Hire Rate", unit: "USD/hari", axisDecimals: 0 },
] as const;
type Metric = (typeof metrics)[number];

function rateRange(low?: string, high?: string) {
  const first = fmt(low);
  const last = fmt(high);
  return first === last ? first : `${first}–${last}`;
}

function QuoteSource({ quote }: { quote: ForwardQuote }) {
  return <>
    {quote.source_url
      ? <a href={quote.source_url} target="_blank" rel="noreferrer" className="underline">{quote.provider}</a>
      : (quote.provider ?? "Belum tersedia")}
    <span className="block text-freight-muted">
      {[quote.observed_on, quote.delay_minutes && `Delay ${quote.delay_minutes} menit`,
        quote.cached && "Data tersimpan"].filter(Boolean).join(" · ")}
    </span>
  </>;
}

function plotPoint(point: ForwardPoint, field: Metric["field"]) {
  const { low, high } = point.range ?? { low: point, high: point };
  const lower = Number(low[field] ?? NaN);
  const upper = Number(high[field] ?? NaN);
  const values = Number.isFinite(lower) && Number.isFinite(upper) && lower <= upper
    ? { low: lower, high: upper }
    : undefined;
  return { ...point, low, high, values, rate: values ? rateRange(low[field], high[field]) : "-" };
}

function ForwardChart({ points, metric }: {
  points: ReturnType<typeof plotPoint>[];
  metric: Metric;
}) {
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(760);
  useEffect(() => {
    const node = container.current;
    if (!node) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  const values = points.flatMap(point => point.values ? [point.values.low, point.values.high] : []);
  const narrow = width < 560;
  const height = narrow ? 220 : 300;
  const leftEdge = 64;
  const rightEdge = Math.max(leftEdge + 1, width - 24);
  const top = 20;
  const bottom = height - 36;
  const low = Math.min(...values);
  const high = Math.max(...values);
  const padding = Math.max((high - low) * 0.1, metric.axisDecimals ? 0.05 : 2);
  const floor = low - padding;
  const ceiling = high + padding;
  const x = (index: number) => leftEdge + index * (rightEdge - leftEdge) / Math.max(1, points.length - 1);
  const y = (amount: number) => bottom - (amount - floor) * (bottom - top) / (ceiling - floor);

  return (
    <div ref={container} className="mt-4 mb-5 min-w-0">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-xs text-freight-muted">
        <span>{metric.unit}</span>
        <ul className="flex flex-wrap gap-x-4 gap-y-1" aria-label="Legenda kurva">
          <li className="flex items-center gap-1.5"><span aria-hidden="true" className="size-2 rounded-full bg-emerald-600" />High</li>
          <li className="flex items-center gap-1.5"><span aria-hidden="true" className="size-2 rounded-full bg-rose-600" />Low</li>
        </ul>
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} role="img"
        aria-label={`${metric.label} bulanan (${metric.unit})`} className="block w-full">
        {[0, 1, 2, 3].map(index => {
          const position = top + index * (bottom - top) / 3;
          const value = ceiling - index * (ceiling - floor) / 3;
          return <g key={index}>
            <line x1={leftEdge} x2={rightEdge} y1={position} y2={position} strokeDasharray="3 5" className="stroke-freight-line" />
            <text x={leftEdge - 9} y={position} dy=".35em" textAnchor="end" fontSize="11" className="fill-freight-muted">
              {fmt(value, metric.axisDecimals)}
            </text>
          </g>;
        })}
        {points.map((point, index) => {
          const current = point.values;
          const previous = points[index - 1]?.values;
          const next = points[index + 1]?.values;
          const previousMiddle = previous && y((previous.high + previous.low) / 2);
          const currentMiddle = current && y((current.high + current.low) / 2);
          const label = monthLabel.format(new Date(`${point.month}-01T00:00:00Z`));
          const left = x(index - 1);
          const right = x(index);
          return (
            <g key={point.month}>
              {current && <>
                <title>{label} · {point.rate} {metric.unit}</title>
                {previous && <>
                  <polygon points={`${left},${y(previous.high)} ${right},${y(current.high)} ${right},${currentMiddle} ${left},${previousMiddle}`}
                    className="fill-emerald-500/25" />
                  <polygon points={`${left},${previousMiddle} ${right},${currentMiddle} ${right},${y(current.low)} ${left},${y(previous.low)}`}
                    className="fill-rose-500/25" />
                  <line x1={left} y1={y(previous.high)} x2={right} y2={y(current.high)} className="stroke-emerald-600" strokeWidth="1.5" />
                  <line x1={left} y1={y(previous.low)} x2={right} y2={y(current.low)} className="stroke-rose-600" strokeWidth="1.5" />
                </>}
                {!previous && !next && <>
                  <line x1={right} x2={right} y1={y(current.high)} y2={y(current.low)} className="stroke-freight-control" />
                  <circle cx={right} cy={y(current.high)} r={3} className="fill-emerald-600" />
                  <circle cx={right} cy={y(current.low)} r={3} className="fill-rose-600" />
                </>}
              </>}
              {(!narrow || points.length <= 6 || index % 2 === 0) &&
                <text x={right} y={height - 12} textAnchor="middle" fontSize="11" className="fill-freight-muted">{label}</text>}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

function ForwardSection({ forward, metric, appliedMonth }: {
  forward: ForwardHire;
  metric: Metric;
  appliedMonth?: string;
}) {
  const points = forward.points.map(point => plotPoint(point, metric.field));
  return (
    <section className="w-full min-w-0 rounded-lg border border-freight-line bg-freight-canvas/45 p-4 sm:p-5" aria-label={metric.title}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-2">
        <h3 className="text-base font-semibold">{metric.title}</h3>
        {metric.field === "usd_day" && forward.proxy && <span className="text-xs text-freight-muted">Supramax 10TC · Proxy Ultramax</span>}
      </div>
      {points.some(point => point.values) && <ForwardChart points={points} metric={metric} />}
      {points.length ? <div className="mt-4 overflow-x-auto"><table className="w-full text-sm [&_td]:px-2 [&_td]:py-2 [&_th]:px-2 [&_th]:py-2">
        <thead><tr><th scope="col">Bulan</th><th scope="col">{metric.label} ({metric.unit})</th><th scope="col">Sumber batas</th></tr></thead>
        <tbody>
          {points.map(point => (
            <tr key={point.month} aria-current={point.month === appliedMonth ? true : undefined}
              className={point.month === appliedMonth ? "bg-freight-notice/70 font-semibold" : undefined}>
              <td className="whitespace-nowrap">{monthLabel.format(new Date(`${point.month}-01T00:00:00Z`))}
                {point.contract_period?.includes("-Q") && <span className="block whitespace-nowrap text-freight-muted">
                  {point.contract_period.split("-").reverse().join(" ")}
                </span>}</td>
              <td className="whitespace-nowrap tabular-nums">{point.rate}</td>
              <td>{point.low.provider === point.high.provider ? <>
                <QuoteSource quote={point.low} />
                {(point.source_count ?? 0) > 1 &&
                  <span className="block text-xs text-freight-muted">{point.source_count} sumber dibandingkan</span>}
              </> : <div className="flex flex-wrap gap-x-5 gap-y-1">
                <div><span className="text-rose-700">Low</span> <QuoteSource quote={point.low} /></div>
                <div><span className="text-emerald-700">High</span> <QuoteSource quote={point.high} /></div>
              </div>}</td>
            </tr>
          ))}
        </tbody>
      </table></div> : <p className="text-xs text-freight-muted">Kurva bulanan belum tersedia.</p>}
    </section>
  );
}

export function ForwardCurve({ forward }: { forward: ForwardHire }) {
  const appliedMonth = forward.status === "applied" ? forward.selected?.month : undefined;
  const checked = forward.checked_at ? new Date(forward.checked_at) : null;
  const unavailable = Object.entries(forward.source_status ?? {}).filter(([, status]) => status === "unavailable");
  const checkedLabel = checked && Number.isFinite(checked.getTime()) ? checkLabel.format(checked) : null;
  return (
    <div className="@container mt-4 space-y-4">
      <div className="grid grid-cols-1 items-start gap-4 @min-[54rem]:grid-cols-2">
        {metrics.map(metric => <ForwardSection key={metric.field} forward={forward} metric={metric} appliedMonth={appliedMonth} />)}
      </div>
      {(unavailable.length > 0 || checkedLabel) && (
        <div className="px-1 text-xs text-freight-muted">
          {unavailable.map(([source]) => (
            <p key={source} className="mt-1">{providers[source as keyof typeof providers] ?? source} belum tersedia.</p>
          ))}
          {checkedLabel && <p className="mt-2">Dicek {checkedLabel} WIB</p>}
        </div>
      )}
    </div>
  );
}
