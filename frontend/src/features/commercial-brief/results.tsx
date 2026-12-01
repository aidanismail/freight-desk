import { lazy, Suspense } from "react";
import { Download } from "lucide-react";
import {
  download,
  type Case,
  type Catalog,
  type Evaluation,
  type Row,
  type VesselClass
} from "../../api/client";
import { Select } from "../../components/fields";
import { Button } from "../../components/ui/button";
import { fmt } from "../../lib/number-format";
import { caseFilename } from "../case-history/storage";

const BriefContent = lazy(() => import("./brief-content"));
const vesselClasses = { Handysize: "Handysize", Supramax: "Supramax" };
const activities = [
  ["days", "Hari"],
  ["hire_usd", "Hire (USD)"],
  ["bunker_usd", "Bunker (USD)"],
  ["port_da_usd", "Biaya pelabuhan (USD)"],
  ["total_usd", "Total (USD)"]
];
const quantities: Record<string, string> = {
  minimum: "Minimum",
  nominal: "Nominal",
  maximum: "Maksimum"
};
function operationLabel(port: Case["ports"]["load"], catalog?: Catalog) {
  const code = String(port.terms);
  const terms =
    port.time_basis === "calendar"
      ? "Kalender operasi"
      : (catalog?.terms[code]?.label?.split(" · ")[0] ?? code);
  return fmt(port.rate_mt_day, 0) + " MT/hari · " + terms;
}

function FreightCard({
  data,
  family,
  row,
  maximum,
  action,
  catalog
}: {
  data: Case;
  family: string;
  row: Row;
  maximum?: Row;
  action: string;
  catalog?: Catalog;
}) {
  const { load, discharge } = data.ports;
  const commodity =
    catalog?.commodities[String(data.commodity)] ?? String(data.commodity);
  const route = [load, discharge]
    .map((port) => [port.name, port.country].filter(Boolean).join(", "))
    .join(" → ");
  const excess = maximum?.capacity?.excess_mt;
  const details = [
    ["Kelas kapal", family],
    ["Quantity", fmt(row.cargo_mt, 0) + " MT"],
    ["Kapasitas muat harian", operationLabel(load, catalog)],
    ["Kapasitas bongkar harian", operationLabel(discharge, catalog)],
    ["Durasi voyage", row.feasible ? fmt(row.days) + " hari" : "—"],
    [
      "Kapasitas muat estimasi",
      row.capacity ? fmt(row.capacity.limit_mt, 0) + " MT" : "—"
    ]
  ];
  const selling = row.commercial;
  return (
    <article
      aria-label="Ringkasan Commercial Brief"
      className="mt-4 overflow-hidden rounded-xl border border-pilog-line border-t-[3px] border-t-pilog-primary"
    >
      <div className="grid gap-4 bg-pilog-notice/75 p-4 sm:p-5 md:grid-cols-[minmax(10rem,auto)_1fr] md:items-center md:gap-6">
        <div>
          <p className="text-sm font-medium text-pilog-muted">
            Indikasi freight
          </p>
          {row.feasible ? (
            <>
              <p className="mt-1 text-[clamp(1.8rem,5vw,3rem)] leading-none font-bold tracking-tight text-pilog-action tabular-nums">
                {fmt(row.minimum_offer_usd_mt)}{" "}
                <span className="inline-block text-sm font-semibold tracking-normal text-pilog-muted">
                  USD/MT
                </span>
              </p>
              <p className="mt-1.5 text-xs text-pilog-muted">
                Basis biaya voyage
              </p>
            </>
          ) : (
            <p className="mt-1 font-semibold text-pilog-danger">
              Belum dapat dihitung
            </p>
          )}
        </div>
        <div className="min-w-0 border-t border-pilog-line pt-3 md:border-t-0 md:border-l md:pt-0 md:pl-6">
          <h3 className="mb-1 wrap-anywhere text-base">{route}</h3>
          <p className="text-sm text-pilog-muted">{commodity}</p>
          <p className="mt-0.5 text-sm text-pilog-muted">
            {fmt(data.distance_nm, 0)} NM
          </p>
          {!row.feasible && (
            <p className="mt-2 text-sm font-medium">{action}</p>
          )}
        </div>
      </div>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-3 p-4 sm:p-5 lg:grid-cols-3">
        {details.map(([label, value]) => (
          <div key={label} className="min-w-0">
            <dt className="text-xs text-pilog-muted">{label}</dt>
            <dd className="mt-0.5 text-sm font-medium tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
      {row.feasible && maximum?.capacity && !maximum.feasible && (
        <p className="px-4 pb-3 text-sm text-pilog-danger sm:px-5">
          Muatan maksimum {fmt(maximum.cargo_mt, 0)} MT melebihi kapasitas
          {excess == null ? "." : " sebesar " + fmt(excess) + " MT."}
        </p>
      )}
      {row.feasible && (
        <dl className="grid grid-cols-2 gap-x-4 gap-y-3 border-t border-pilog-line bg-pilog-canvas/65 px-4 py-3 sm:px-5 lg:grid-cols-3">
          <div>
            <dt className="text-xs text-pilog-muted">Total biaya</dt>
            <dd className="mt-0.5 text-sm font-semibold tabular-nums">
              USD {fmt(row.total_usd, 0)}
            </dd>
          </div>
          {selling && (
            <>
              <div>
                <dt className="text-xs text-pilog-muted">Tarif jual</dt>
                <dd className="mt-0.5 text-sm font-semibold tabular-nums">
                  {fmt(data.selling_freight_usd_mt)} USD/MT
                </dd>
              </div>
              <div>
                <dt className="text-xs text-pilog-muted">Surplus / defisit</dt>
                <dd
                  className={
                    "mt-0.5 text-sm font-semibold tabular-nums " +
                    (Number(selling.surplus_usd) < 0
                      ? "text-pilog-negative"
                      : "text-pilog-positive")
                  }
                >
                  USD {fmt(selling.surplus_usd)}
                </dd>
              </div>
            </>
          )}
        </dl>
      )}
    </article>
  );
}

function FreightDetails({ rows }: { rows: Record<string, Row> }) {
  const capacity = rows.nominal.capacity;
  const ledger = rows.nominal.ledger ?? [];
  const headroom = fmt(capacity?.cargo_headroom_mt, 0);
  return (
    <details>
      <summary>Rincian biaya dan toleransi</summary>
      {capacity?.hold_utilisation_percent != null && (
        <p className="mb-3 text-sm">
          Utilisasi ruang palka <strong>{fmt(capacity.hold_utilisation_percent, 1)}%</strong>
          {Number(capacity.cargo_headroom_mt) >= 1 && (
            <> · Sisa kapasitas muat estimasi <strong>{headroom} MT</strong></>
          )}
        </p>
      )}
      {ledger.length > 0 && <div className="overflow-x-auto">
        <table>
          <thead>
            <tr>
              <th>Aktivitas</th>
              {activities.map(([key, label]) => (
                <th key={key}>{label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ledger.map((line, i) => (
              <tr key={i}>
                <td>{String(line.activity)}</td>
                {activities.map(([key]) => (
                  <td key={key}>{fmt(line[key], key === "port_da_usd" ? 0 : 2)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>}
      <div className="overflow-x-auto">
        <table>
          <thead>
            <tr>
              <th>Muatan</th>
              <th>MT</th>
              <th>Hari</th>
              <th>Freight (USD/MT)</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(rows).map(([key, row]) => (
              <tr key={key}>
                <td>{quantities[key] ?? key}</td>
                <td>{fmt(row.cargo_mt)}</td>
                <td>{fmt(row.days)}</td>
                <td>
                  {row.feasible ? fmt(row.freight_usd_mt) : "Periksa kapasitas"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

export function Results({
  evaluation,
  latestFearnpulse,
  catalog,
  riskEnabled,
  busy,
  changeVessel
}: {
  evaluation: Evaluation;
  latestFearnpulse?: string | null;
  catalog?: Catalog;
  riskEnabled: boolean;
  busy: boolean;
  changeVessel: (family: VesselClass) => void;
}) {
  const { result, case: data, brief } = evaluation;
  const family = result.vessel_class ?? Object.keys(result.classes)[0];
  const rows = result.classes[family];
  const risk = riskEnabled ? result.risk_assessment : undefined;
  const canShowBrief = riskEnabled || !result.risk_assessment;
  const primary = risk?.primary;
  const baseline =
    primary &&
    result.classes[primary.vessel_class]?.nominal?.commercial?.surplus_usd;
  const stress =
    primary &&
    risk?.classes[primary.vessel_class]?.scenarios.find(
      (row) => row.driver === primary.driver
    );

  return (
    <section
      id="hasil"
      className="workspace-section scroll-mt-4"
      aria-labelledby="brief"
    >
      <div className="flex flex-wrap items-end justify-between gap-3">
        <h2 id="brief" className="mb-0 font-black">
          Commercial Brief
        </h2>
        <div className="flex flex-wrap items-end gap-2">
          {result.vessel_class && (
            <fieldset disabled={busy} className="min-w-36">
              <Select
                label="Kelas kapal"
                options={vesselClasses}
                value={result.vessel_class}
                change={(name) => changeVessel(name as VesselClass)}
              />
            </fieldset>
          )}
          {canShowBrief && (
            <Button
              variant="outline"
              disabled={busy}
              onClick={() =>
                download(
                  brief,
                  caseFilename(data) + "-commercial-brief.md",
                  "text/markdown;charset=utf-8"
                )
              }
            >
              <Download aria-hidden /> Download brief
            </Button>
          )}
        </div>
      </div>
      {rows && (
        <FreightCard
          data={data}
          family={family}
          row={rows.nominal}
          maximum={rows.maximum}
          action={result.recommendation.action}
          catalog={catalog}
        />
      )}
      {primary && (
        <div className="mt-3 rounded-lg bg-pilog-notice px-3.5 py-2.5 text-sm">
          <p className="font-semibold">
            {primary.owner ? primary.owner + " · " : ""}
            {primary.vessel_class}
          </p>
          <p>
            {primary.team} · {primary.action}
          </p>
          {baseline != null && stress?.surplus_usd != null && (
            <p>
              Surplus awal USD {fmt(baseline)} → hasil skenario USD{" "}
              {fmt(stress.surplus_usd)}.
              {stress.margin_basis && <small> {stress.margin_basis}.</small>}
            </p>
          )}
        </div>
      )}
      {risk && !risk.scope_matches && (
        <p className="mt-3 rounded-lg bg-pilog-notice px-3.5 py-2.5 text-sm">
          Rute, muatan atau jadwal berubah. Konfirmasi lagi cakupan komitmen.
        </p>
      )}
      {rows?.nominal.capacity && <FreightDetails rows={rows} />}
      {canShowBrief ? (
        <Suspense
          fallback={
            <p className="mt-3 text-sm text-pilog-muted" role="status">
              Memuat brief…
            </p>
          }
        >
          <BriefContent
            brief={brief}
            latestFearnpulse={latestFearnpulse !== data.market_snapshot?.fetched_at ? latestFearnpulse : undefined}
          />
        </Suspense>
      ) : (
        <p className="mt-3 text-sm text-pilog-muted">
          Hitung ulang untuk membuat Commercial Brief terbaru.
        </p>
      )}
    </section>
  );
}
