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
import { portTimeBasis } from "../voyage/port-operation-fields";
import BriefContent from "./brief-content";
import { ForwardCurve } from "./forward-curve";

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
const constraintLabels: Record<string, string> = {
  VOLUME: "Volume", WEIGHT: "Berat", GROSS_DWT: "Batas atas DWT",
  DRAFT_LOAD: "Draft pelabuhan muat", DRAFT_DISCHARGE: "Draft pelabuhan bongkar",
  DOCUMENTED_CARGO_LIMIT: "Batas dari dokumen"
};
function portDetail(port: Case["ports"]["load"], operation: "muat" | "bongkar", catalog?: Catalog) {
  const method = port.transfer_method;
  const rate = method == null ? port.rate_mt_day ?? port.transfer_value : port.transfer_value;
  if (method === "fixed_days") return [`Durasi ${operation}`, rate == null ? "—" : `${fmt(rate)} hari`];
  const unit = method === "mt_hour" ? "MT/jam" : method === "m3_hour" ? "m³/jam" : "MT/hari";
  const label = unit === "MT/hari" ? `Kapasitas ${operation} harian` : `Laju ${operation}`;
  const code = String(port.terms ?? "SHINC");
  const terms = portTimeBasis(key => port[key]) === "calendar"
    ? "Kalender operasi" : catalog?.terms[code]?.label?.split(" · ")[0] ?? code;
  return [label, rate == null ? "—" : `${fmt(rate, unit === "MT/hari" ? 0 : 2)} ${unit} · ${terms}`];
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
    data.commodity_snapshot?.name ?? catalog?.commodities[String(data.commodity)] ?? String(data.commodity);
  const route = [load, discharge]
    .map((port) => [port.name, port.country].filter(Boolean).join(", "))
    .join(" → ");
  const details = [
    ["Kelas kapal", family],
    ["Quantity", fmt(row.cargo_mt, 0) + " MT"],
    portDetail(load, "muat", catalog),
    portDetail(discharge, "bongkar", catalog),
    ["Durasi voyage", row.feasible ? fmt(row.days) + " hari" : "—"],
    [
      row.capacity?.capacity_is_provisional ? "Batas atas muatan estimasi" : "Kapasitas muat estimasi",
      row.capacity?.limit_mt != null ? fmt(row.capacity.limit_mt, 0) + " MT" : "—"
    ]
  ];
  const selling = row.commercial;
  return (
    <article
      aria-label="Ringkasan Commercial Brief"
      className="mt-4 overflow-hidden rounded-xl border border-freight-line border-t-[3px] border-t-freight-primary"
    >
      <div className="grid gap-4 bg-freight-notice/75 p-4 sm:px-5 md:grid-cols-[auto_minmax(0,1fr)] md:items-center md:gap-6">
        <div>
          <p className="text-sm font-medium text-freight-muted">Indikasi freight</p>
          {row.feasible && row.minimum_offer_usd_mt != null ? (
            <p className="mt-1 text-3xl leading-tight font-bold tracking-tight text-freight-action tabular-nums">
              {fmt(row.minimum_offer_usd_mt)}{" "}
              <span className="text-sm font-semibold tracking-normal text-freight-muted">USD/MT</span>
            </p>
          ) : (
            <p className="mt-1 text-sm font-semibold text-freight-danger">Belum dapat dihitung</p>
          )}
        </div>
        <div className="min-w-0 border-t border-freight-line pt-3 md:border-t-0 md:border-l md:pt-0 md:pl-6">
          <h3 className="mb-1 wrap-anywhere text-base">{route}</h3>
          <p className="text-sm text-freight-muted">{commodity} · {fmt(data.distance_nm, 0)} NM</p>
          {row.feasible && row.status === "PROVISIONAL" && <p className="mt-1 text-sm text-freight-muted">Estimasi awal</p>}
          {!row.feasible && <p className="mt-2 text-sm font-medium">{action}</p>}
        </div>
      </div>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-3 p-4 sm:p-5 lg:grid-cols-3">
        {details.map(([label, value]) => (
          <div key={label} className="min-w-0">
            <dt className="text-xs text-freight-muted">{label}</dt>
            <dd className="mt-0.5 text-sm font-medium tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
      {row.feasible && maximum?.status === "CAPACITY_FAIL" && (
        <p className="px-4 pb-3 text-sm sm:px-5">
          <strong>Indikasi untuk {fmt(row.cargo_mt, 0)} MT.</strong>{" "}
          <span className="text-freight-danger">
            Toleransi +{fmt(data.tolerance_percent, 0)}% ({fmt(maximum.cargo_mt, 0)} MT) melebihi kapasitas kapal.
          </span>
        </p>
      )}
      {row.feasible && (
        <dl className="grid grid-cols-2 gap-x-4 gap-y-3 border-t border-freight-line bg-freight-canvas/65 px-4 py-3 sm:px-5 lg:grid-cols-3">
          <div>
            <dt className="text-xs text-freight-muted">Total biaya</dt>
            <dd className="mt-0.5 text-sm font-semibold tabular-nums">
              USD {fmt(row.total_usd, 0)}
            </dd>
          </div>
          {selling && (
            <>
              <div>
                <dt className="text-xs text-freight-muted">Tarif jual</dt>
                <dd className="mt-0.5 text-sm font-semibold tabular-nums">
                  {fmt(data.selling_freight_usd_mt)} USD/MT
                </dd>
              </div>
              <div>
                <dt className="text-xs text-freight-muted">Surplus / defisit</dt>
                <dd
                  className={
                    "mt-0.5 text-sm font-semibold tabular-nums " +
                    (Number(selling.surplus_usd) < 0
                      ? "text-freight-negative"
                      : "text-freight-positive")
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

function FreightDetails({ rows, data, family }: { rows: Record<string, Row>; data: Case; family: string }) {
  const { nominal } = rows;
  const isGas = data.commodity === "ammonia";
  const capacity = nominal.capacity;
  const ledger = nominal.ledger ?? [];
  const headroom = capacity?.cargo_headroom_mt;
  const tankTotal = capacity?.gross_tank_utilisation_pct;
  const refined = capacity?.requested_cargo_mt != null;
  const utilisation = isGas
    ? capacity?.usable_limit_utilisation_pct ?? capacity?.hold_utilisation_percent
    : capacity?.hold_utilisation_percent;
  const speed = nominal.legs?.laden?.speed_knots ?? data.profiles[family]?.speed_knots;
  const breakdown = [
    { label: "Berlayar (hari)", value: nominal.sea_days, digits: 2, detail: speed != null ? `${fmt(speed, 1)} knot` : null },
    { label: "Operasi muat (hari)", value: nominal.port_times?.load?.operation_days, digits: 2 },
    { label: "Operasi bongkar (hari)", value: nominal.port_times?.discharge?.operation_days, digits: 2 },
    { label: "Tarif sewa (USD/hari)", value: nominal.hire_rate_usd_day, digits: 0 }
  ].filter(({ value }) => value != null);
  const usesDefaultPortCost = ["load", "discharge"].some(side =>
    data.sources[`ports.${side}.port_da_usd`]?.status === "default_assumption");
  return (
    <details>
      <summary>Rincian biaya dan toleransi</summary>
      {nominal.feasible && breakdown.length > 0 && (
        <dl className="my-3 grid grid-cols-2 gap-3 rounded-lg bg-freight-canvas p-3 sm:grid-cols-4">
          {breakdown.map(({ label, value, digits, detail }) => (
            <div key={label}>
              <dt className="text-xs text-freight-muted">{label}</dt>
              <dd className="font-semibold tabular-nums">{fmt(value, digits)}
                {detail && <span className="block text-xs font-normal text-freight-muted">{detail}</span>}
              </dd>
            </div>
          ))}
        </dl>
      )}
      {refined && <dl className="my-3 grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
        <div><dt>Volume yang dibutuhkan</dt><dd>{fmt(capacity?.volume_required_m3)} m³</dd></div>
        {nominal.freight_paying_cargo_mt != null &&
          <div><dt>Dasar tagihan freight</dt><dd>{fmt(nominal.freight_paying_cargo_mt, 0)} MT</dd></div>}
        <div><dt>Draft pelabuhan muat</dt><dd>{capacity?.constraints?.DRAFT_LOAD == null ?
          "Belum terverifikasi" : fmt(capacity.constraints.DRAFT_LOAD) + " MT"}</dd></div>
        <div><dt>Draft pelabuhan bongkar</dt><dd>{capacity?.constraints?.DRAFT_DISCHARGE == null ?
          "Belum terverifikasi" : fmt(capacity.constraints.DRAFT_DISCHARGE) + " MT"}</dd></div>
        {!!capacity?.binding_constraints?.length && <div><dt>Pembatas muatan</dt>
          <dd>{capacity.binding_constraints.map(code => constraintLabels[code] ?? code).join(", ")}</dd></div>}
      </dl>}
      {utilisation != null && refined && isGas && (
        <p className="mb-3 text-sm" title={`Muatan baru saja ${fmt(capacity?.new_cargo_usable_utilisation_pct, 1)}% dari volume pakai`}>
          {capacity?.total_usable_utilisation_pct != null
            ? `Tangki terisi ${fmt(capacity.total_usable_utilisation_pct, 1)}% termasuk heel.`
            : `Muatan baru memakai ${fmt(capacity?.new_cargo_usable_utilisation_pct, 1)}% dari volume tangki pakai. Heel belum terverifikasi.`}
          {nominal.feasible && headroom != null && <>{" "}Sisa terhadap batas estimasi <strong>{fmt(headroom, 0)} MT</strong>.</>}
        </p>
      )}
      {utilisation != null && !(refined && isGas) && (
        <p className="mb-3 text-sm">
          {isGas ? <>
            Tangki terisi {tankTotal != null && <><strong>{fmt(tankTotal, 1)}%</strong> dari volume total · </>}
            <strong>{fmt(utilisation, 1)}%</strong> dari batas volume estimasi
          </> : <>Utilisasi ruang palka <strong>{fmt(utilisation, 1)}%</strong></>}
          {nominal.feasible && headroom != null && Number(headroom) >= 0 && (
            <> · Sisa kapasitas muat <strong>{Number(headroom) > 0 && Number(headroom) < 1 ? "<1" : fmt(headroom, 0)} MT</strong></>
          )}
        </p>
      )}
      {nominal.feasible && usesDefaultPortCost && (
        <p className="mb-3 text-sm text-freight-muted">Biaya pelabuhan memakai nilai awal estimasi.</p>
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
        commodity={data.commodity_snapshot?.name ?? catalog?.commodities[String(data.commodity)] ?? String(data.commodity)} />}
      {evaluation.forward && <ForwardCurve forward={evaluation.forward} />}
      {rows?.nominal.capacity && <FreightDetails rows={rows} data={data} family={family} />}
      {brief ? (
        <BriefContent
          brief={brief}
          latestFearnpulse={latestFearnpulse !== data.market_snapshot?.fetched_at ? latestFearnpulse : undefined}
        />
      ) : (
        <p className="mt-3 text-sm text-freight-muted">
          Hitung ulang untuk membuat Commercial Brief terbaru.
        </p>
      )}
    </section>
  );
}
