import type { ForwardHire } from "../../api/client";
import { fmt } from "../../lib/number-format";

const monthLabel = new Intl.DateTimeFormat("id-ID", { month: "short", year: "2-digit", timeZone: "UTC" });
const checkLabel = new Intl.DateTimeFormat("id-ID", {
  day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Jakarta",
});

export function ForwardCurve({ forward }: { forward: ForwardHire }) {
  const points = forward.points.map(point => ({
    ...point, amount: point.freight_usd_mt == null ? null : Number(point.freight_usd_mt)
  }));
  const values = points.flatMap(point => point.amount == null ? [] : [point.amount]);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const x = (index: number) => 46 + index * 114;
  const y = (amount: number) => high === low ? 42 : 64 - (amount - low) * 43 / (high - low);
  const appliedMonth = forward.status === "applied" ? forward.selected?.month : undefined;
  const checked = forward.checked_at ? new Date(forward.checked_at) : null;
  return (
    <section className="mt-4 max-w-lg rounded-lg border border-pilog-line bg-pilog-canvas/45 p-3" aria-label="Freight berdasarkan FFA">
      <div className="flex flex-wrap items-baseline justify-between gap-x-2">
        <h3 className="mb-1 text-sm">Freight berdasarkan FFA</h3>
        {forward.proxy && <span className="text-xs text-pilog-muted">Supramax 10TC · Proxy Ultramax</span>}
      </div>
      {values.length > 0 && (
        <svg viewBox="0 0 320 93" role="img" aria-label="Indikasi freight per bulan, USD per MT"
          className="mx-auto block w-full max-w-xs text-pilog-action">
          <path d="M16 70H304" fill="none" className="stroke-pilog-line" />
          {points.map((point, index) => {
            const previous = points[index - 1]?.amount;
            const label = monthLabel.format(new Date(`${point.month}-01T00:00:00Z`));
            return (
              <g key={point.month}>
                {point.amount != null && <>
                  {previous != null && <line x1={x(index - 1)} y1={y(previous)} x2={x(index)} y2={y(point.amount)}
                    stroke="currentColor" strokeWidth="2" />}
                  <circle cx={x(index)} cy={y(point.amount)} r={point.month === appliedMonth ? 5 : 3.5} fill="currentColor" />
                  <text x={x(index)} y={y(point.amount) - 8} textAnchor="middle" fontSize="10" fill="currentColor">
                    {fmt(point.freight_usd_mt)}
                  </text>
                </>}
                <text x={x(index)} y="86" textAnchor="middle" fontSize="10" className="fill-pilog-muted">{label}</text>
              </g>
            );
          })}
        </svg>
      )}
      {points.length ? <div className="overflow-x-auto"><table className="w-full text-xs [&_td]:py-1 [&_th]:py-1 [&_td:not(:last-child)]:pr-2 [&_th:not(:last-child)]:pr-2">
        <thead><tr><th>Bulan</th><th>Freight (USD/MT)</th><th>Hire FFA (USD/hari)</th><th>Sumber</th></tr></thead>
        <tbody>
          {points.map(point => (
            <tr key={point.month} className={point.month === appliedMonth ? "bg-pilog-notice/70 font-semibold" : undefined}>
              <td>{monthLabel.format(new Date(`${point.month}-01T00:00:00Z`))}</td>
              <td className="whitespace-nowrap tabular-nums">{fmt(point.freight_usd_mt)}
                {point.amount != null && point.month === appliedMonth && <span className="block text-pilog-action">Dipakai</span>}</td>
              <td className="whitespace-nowrap tabular-nums">{fmt(point.usd_day)}</td>
              <td>{point.source_url ? <a href={point.source_url} target="_blank" rel="noreferrer" className="underline">
                {point.provider} · {point.series}
              </a> : "Belum tersedia"}
                {point.observed_on && <span className="block text-pilog-muted">
                  {point.observed_on}{point.fallback && " · Alternatif"}{point.cached && " · Data tersimpan"}
                </span>}</td>
            </tr>
          ))}
        </tbody>
      </table></div> : <p className="text-xs text-pilog-muted">Kurva bulanan belum tersedia.</p>}
      {checked && Number.isFinite(checked.getTime()) &&
        <p className="mt-2 text-xs text-pilog-muted">Dicek {checkLabel.format(checked)} WIB</p>}
    </section>
  );
}
