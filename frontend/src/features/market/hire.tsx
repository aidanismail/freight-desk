import type { Case, VesselClass, VesselScreen } from "../../api/client";
import { Input } from "../../components/fields";
import { fmt } from "../../lib/number-format";
import { cn } from "../../lib/utils";
import type { Edit } from "../voyage/inputs";

const PROFILE: [string, string][] = [
  ["dwt_mt", "DWT (MT)"],
  ["summer_draft_m", "Summer draft (m)"],
  ["grain_m3", "Volume palka (m³)"],
  ["tpc_mt_cm", "TPC (MT/cm)"],
  ["speed_knots", "Kecepatan laden (knot)"],
  ["sea_vlsfo_mt_day", "VLSFO saat berlayar (MT/hari)"],
  ["sea_lsmgo_mt_day", "LSMGO saat berlayar (MT/hari)"],
  ["port_vlsfo_mt_day", "VLSFO di pelabuhan (MT/hari)"],
  ["port_lsmgo_mt_day", "LSMGO di pelabuhan (MT/hari)"],
  ["bunkers_allowance_mt", "Alokasi berat bunker (MT)"],
  ["constants_allowance_mt", "Alokasi berat constants kapal (MT)"]
];
const GAS_PROFILE: [string, string][] = [
  ["tank_m3", "Volume tangki (m³)"],
  ["ammonia_cargo_limit_mt", "Batas muat NH₃ dari dokumen (MT)"],
  ["ballast_speed_knots", "Kecepatan ballast (knot)"],
  ["ballast_vlsfo_mt_day", "VLSFO ballast (MT/hari)"],
  ["ballast_lsmgo_mt_day", "LSMGO ballast (MT/hari)"]
];

export function Hire({
  caseData,
  get,
  edit,
  edits,
  family,
  screen
}: {
  caseData: Case;
  get: (path: string) => unknown;
  edit: Edit;
  edits: Record<string, unknown>;
  family: VesselClass;
  screen?: VesselScreen;
}) {
  const field = (path: string, label: string) => (
    <Input
      key={path}
      label={label}
      type={path.endsWith("hire_usd_day") ? "grouped-integer" : "number"}
      value={get(path)}
      change={(v) => edit(path, v || null)}
    />
  );
  const sourceDescription = (path: string) => {
    const source = caseData.sources[path];
    if (path in edits || source?.status === "manual_override")
      return "Tarif diisi manual";
    if (source?.benchmark_code) {
      if (source.provider !== "FreightX") return "Tarif dari kasus tersimpan";
      const basis = source.scope === "class_proxy" ? " · Estimasi Ultramax 63.500 DWT"
        : source.scope === "class_average" ? " · Rata-rata kelas" : "";
      return `FreightX · ${source.benchmark_code}${source.observed_on ? " · " + source.observed_on : ""}${basis}`;
    }
    if (source?.status === "unavailable") return "Isi tarif sewa kapal";
    return source?.status === "historical_replay"
      ? "Nilai dari paket historis"
      : "Nilai awal untuk estimasi";
  };
  const isGas = caseData.commodity === "ammonia";
  const fields = isGas
    ? [...GAS_PROFILE, ...PROFILE.filter(([key]) => key !== "grain_m3")]
    : PROFILE;
  const hirePath = "hire_usd_day" in caseData.profiles[family]
    ? `profiles.${family}.hire_usd_day` : "hire_usd_day";
  return (
    <section className="workspace-section">
      <h2 className="font-black">Kapal dan Tarif Sewa</h2>
      <div className={cn(
        "mb-3 max-w-sm space-y-1.5",
        screen?.status === "FITS" && "[&_label]:text-lg [&_label]:font-bold [&_label]:text-pilog-primary"
      )}>
        {field(hirePath, `${family} (USD/hari)`)}
        <small className="block">{sourceDescription(hirePath)}</small>
        {isGas && caseData.market_snapshot?.gas_rates?.[family] && (
          <small className="block">Fearnpulse LPG · USD {fmt(caseData.market_snapshot.gas_rates[family].value, 0)}/bulan
            {" · "}{caseData.market_snapshot.gas_rates[family].source_observed_on}</small>
        )}
      </div>
      {screen?.status === "FITS" && <p className="mb-3 text-sm text-pilog-muted">
        Kapasitas muat estimasi {fmt(screen.limit_mt, 0)} MT
      </p>}
      {screen?.status === "CAPACITY_FAIL" && <p className="mb-3 text-sm text-pilog-danger" role="status">
        Muatan melebihi kapasitas {family}. Batas estimasi {fmt(screen.limit_mt, 0)} MT.
      </p>}
      {screen?.status === "INPUT_ERROR" && <p className="mb-3 text-sm text-pilog-danger" role="status">
        {isGas ? `Lengkapi spesifikasi ${family} untuk menghitung batas muat.`
          : `Periksa spesifikasi ${family} dan batas draft pelabuhan.`}
      </p>}
      <details>
        <summary>Spesifikasi dan konsumsi bahan bakar</summary>
        <div className="grid grid-cols-1 gap-3.5 min-[420px]:grid-cols-2 lg:grid-cols-3 [&>*]:min-w-0">
          {fields.map(([key, label]) => field(`profiles.${family}.${key}`, label))}
        </div>
      </details>
    </section>
  );
}
