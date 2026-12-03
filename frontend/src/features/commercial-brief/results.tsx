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
import { MarketContext } from "../market/context";
import BriefContent from "./brief-content";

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

function gasOperationLabel(port: Case["ports"]["load"]) {
  const units: Record<string, string> = { mt_hour: "MT/jam", m3_hour: "m³/jam", mt_day: "MT/hari", fixed_days: "hari" };
  const unit = units[String(port.transfer_method || "mt_day")];
  if (!unit || port.transfer_value == null) return "—";
  const value = `${fmt(port.transfer_value, unit === "MT/hari" ? 0 : 2)} ${unit}`;
  if (port.transfer_method === "fixed_days") return value;
  const calendar = (port.time_basis ?? (port.transfer_hours_basis === "working" ? "calendar" : "factor")) === "calendar";
  return `${value} · ${calendar ? "Kalender operasi" : port.terms ?? "SHINC"}`;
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
  const currentGas = data.formula_version === "FD.5";
  const labels = currentGas ? ["Transfer muat", "Transfer bongkar"] : ["Kapasitas muat harian", "Kapasitas bongkar harian"];
  const details = [
    ["Kelas kapal", family],
    ["Quantity", fmt(row.cargo_mt, 0) + " MT"],
    [labels[0], currentGas ? gasOperationLabel(load) : operationLabel(load, catalog)],
    [labels[1], currentGas ? gasOperationLabel(discharge) : operationLabel(discharge, catalog)],
    ["Durasi voyage", row.feasible ? fmt(row.days) + " hari" : "—"],
    [
      "Kapasitas muat estimasi",
      row.capacity?.limit_mt != null ? fmt(row.capacity.limit_mt, 0) + " MT" : "—"
    ]
  ];
  const selling = row.commercial;
  return (
    <article
      aria-label="Ringkasan Commercial Brief"
      className="mt-4 overflow-hidden rounded-xl border border-pilog-line border-t-[3px] border-t-pilog-primary"
    >
      <div className="grid gap-4 bg-pilog-notice/75 p-4 sm:px-5 md:grid-cols-[auto_minmax(0,1fr)] md:items-center md:gap-6">
        <div>
          <p className="text-sm font-medium text-pilog-muted">Indikasi freight</p>
          {row.feasible && row.minimum_offer_usd_mt != null ? (
            <p className="mt-1 text-3xl leading-tight font-bold tracking-tight text-pilog-action tabular-nums">
              {fmt(row.minimum_offer_usd_mt)}{" "}
              <span className="text-sm font-semibold tracking-normal text-pilog-muted">USD/MT</span>
            </p>
          ) : (
            <p className="mt-1 text-sm font-semibold text-pilog-danger">Belum dapat dihitung</p>
          )}
        </div>
        <div className="min-w-0 border-t border-pilog-line pt-3 md:border-t-0 md:border-l md:pt-0 md:pl-6">
          <h3 className="mb-1 wrap-anywhere text-base">{route}</h3>
          <p className="text-sm text-pilog-muted">{commodity} · {fmt(data.distance_nm, 0)} NM</p>
          {!row.feasible && <p className="mt-2 text-sm font-medium">{action}</p>}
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
      {row.feasible && maximum?.status === "CAPACITY_FAIL" && (
        <p className="px-4 pb-3 text-sm sm:px-5">
          <strong>Indikasi untuk {fmt(row.cargo_mt, 0)} MT.</strong>{" "}
          <span className="text-pilog-danger">
            Toleransi +{fmt(data.tolerance_percent, 0)}% ({fmt(maximum.cargo_mt, 0)} MT) melebihi kapasitas kapal.
          </span>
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

function FreightDetails({ rows, isGas }: { rows: Record<string, Row>; isGas: boolean }) {
  const capacity = rows.nominal.capacity;
  const ledger = rows.nominal.ledger ?? [];
  const headroom = capacity?.cargo_headroom_mt;
  const tankTotal = capacity?.gross_tank_utilisation_pct;
  const tankLimit = capacity?.usable_limit_utilisation_pct ?? capacity?.hold_utilisation_percent;
  const hasTimeline = ledger.some(line => line.start_at);
  const columns = hasTimeline ? [
    ...activities.slice(0, 2), ["vlsfo_mt", "VLSFO (MT)"], ["lsmgo_mt", "LSMGO (MT)"],
    ...activities.slice(2, 4), ["other_usd", "Biaya lain (USD)"], activities[4]
  ] : activities;
  return (
    <details>
      <summary>Rincian biaya dan toleransi</summary>
      {isGas && rows.nominal.feasible && headroom != null && (
        <p className="mb-3 text-sm">
          {Number(headroom) === 0 ? "Muatan mencapai batas estimasi." : Number(headroom) < 1
            ? "Sisa kapasitas muat kurang dari 1 MT." : <>
            Sisa kapasitas muat sekitar <strong>{fmt(headroom, 0)} MT</strong>.
          </>}
        </p>
      )}
      {isGas && tankLimit != null && (
        <p className="mb-3 text-sm">
          Tangki terisi {tankTotal != null && <><strong>{fmt(tankTotal, 1)}%</strong> dari volume total · </>}
          <strong>{fmt(tankLimit, 1)}%</strong> dari batas volume estimasi.
        </p>
      )}
      {!isGas && capacity?.hold_utilisation_percent != null && (
        <p className="mb-3 text-sm">
          Utilisasi ruang palka <strong>{fmt(capacity.hold_utilisation_percent, 1)}%</strong>
          {Number(headroom) >= 1 && (
            <> · Sisa kapasitas muat estimasi <strong>{fmt(headroom, 0)} MT</strong></>
          )}
        </p>
      )}
      {rows.nominal.vlsfo_mt != null && <p className="mb-3 text-sm">
        VLSFO {fmt(rows.nominal.vlsfo_mt)} MT · LSMGO {fmt(rows.nominal.lsmgo_mt)} MT
      </p>}
      {ledger.length > 0 && <div className="overflow-x-auto">
        <table>
          <thead>
            <tr>
              <th>Aktivitas</th>
              {hasTimeline && <th>Mulai–selesai</th>}
              {columns.map(([key, label]) => (
                <th key={key}>{label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ledger.map((line, i) => (
              <tr key={i}>
                <td>{String(line.activity)}</td>
                {hasTimeline && <td>{String(line.start_local ?? line.start_at ?? "—")}
                  <br />{String(line.end_local ?? line.end_at ?? "—")}</td>}
                {columns.map(([key]) => (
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
              <th>Indikasi freight (USD/MT)</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(rows).map(([key, row]) => (
              <tr key={key}>
                <td>{quantities[key] ?? key}</td>
                <td>{fmt(row.cargo_mt)}</td>
                <td>{fmt(row.days)}</td>
                <td>
                  {row.feasible ? fmt(row.minimum_offer_usd_mt) :
                    row.status === "INPUT_ERROR" ? "Periksa input" :
                    row.status === "COMPATIBILITY_FAIL" ? "Kompatibilitas tidak sesuai" : "Tidak muat"}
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
  busy,
  changeVessel
}: {
  evaluation: Evaluation;
  latestFearnpulse?: string | null;
  catalog?: Catalog;
  busy: boolean;
  changeVessel: (family: VesselClass) => void;
}) {
  const { result, case: data, brief } = evaluation;
  const family = result.vessel_class ?? Object.keys(result.classes)[0];
  const rows = result.classes[family];
  const options = catalog?.vessel_options?.[String(data.commodity)] ?? Object.keys(data.profiles);
  const usesStoredProfiles = options.some((name) => !(name in data.profiles));
  const eligible = result.eligible_vessels ?? options;
  const unavailable = options.filter(name => !eligible.includes(name));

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
                options={Object.fromEntries(options.map((name) => [name, unavailable.includes(name) ? `${name} · Tidak memenuhi kapasitas` : name]))}
                disabledOptions={unavailable}
                value={usesStoredProfiles ? "" : result.vessel_class}
                change={(name) => changeVessel(name as VesselClass)}
              />
            </fieldset>
          )}
          {brief && (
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
      {rows && <MarketContext market={evaluation.market} nominal={rows.nominal} family={family}
        commodity={catalog?.commodities[String(data.commodity)] ?? String(data.commodity)} />}
      {rows?.nominal.capacity && <FreightDetails rows={rows} isGas={data.commodity === "ammonia"} />}
      {brief ? (
        <BriefContent
          brief={brief}
          latestFearnpulse={latestFearnpulse !== data.market_snapshot?.fetched_at ? latestFearnpulse : undefined}
        />
      ) : (
        <p className="mt-3 text-sm text-pilog-muted">
          Hitung ulang untuk membuat Commercial Brief terbaru.
        </p>
      )}
    </section>
  );
}
