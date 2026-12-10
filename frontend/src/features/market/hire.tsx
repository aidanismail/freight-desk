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
  ["bunkers_allowance_mt", "Alokasi bunker di kapal (MT)"],
  ["constants_allowance_mt", "Alokasi berat nonmuatan lainnya (MT)"]
];
const GAS_PROFILE: [string, string][] = [
  ["tank_m3", "Volume tangki (m³)"],
  ["ammonia_cargo_limit_mt", "Batas muat NH₃ dari dokumen (MT)"]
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
  const field = (path: string, label: string, required: boolean) => (
    <Input
      key={path}
      label={label}
      required={required}
      optional={!required}
      type={path.endsWith("hire_usd_day") ? "grouped-integer" : "number"}
      value={get(path)}
      change={(v) => edit(path, v || null)}
    />
  );
  const sourceDescription = (path: string) => {
    const source = caseData.sources[path];
    if (path in edits || source?.status === "manual_override")
      return "Tarif diisi manual";
    if (source?.status === "gas_market_proxy")
      return `Fearnpulse LPG · estimasi kelas · ${source.observed_on} · konversi 30 hari/bulan`;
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
  const currentGas = isGas && caseData.formula_version === "FD.5";
  const profilePath = `profiles.${family}`;
  const usesActivityRates = currentGas && get(`${profilePath}.port_fuel_basis`) === "by_activity";
  const fields = currentGas ? [
    ...GAS_PROFILE,
    ...(get(`${profilePath}.non_cargo_allowance_mt`) == null
      ? [["dwcc_mt", "DWCC dari dokumen (MT)"] as [string, string]] : []),
    ...PROFILE.filter(([key]) => ["dwt_mt", "speed_knots", "sea_vlsfo_mt_day", "sea_lsmgo_mt_day"].includes(key) ||
      (!usesActivityRates && key.startsWith("port_")))
  ] : isGas
    ? [...GAS_PROFILE, ...PROFILE.filter(([key]) => key !== "grain_m3")]
    : PROFILE;
  const hirePath = "hire_usd_day" in caseData.profiles[family]
    ? `profiles.${family}.hire_usd_day` : "hire_usd_day";
  const hireSource = caseData.sources[hirePath];
  const freightxLink = !(hirePath in edits) && hireSource?.status === "market_benchmark" &&
    hireSource.provider === "FreightX" && hireSource.source_url === "https://freightx.gr/reports/"
    ? hireSource.source_url : undefined;
  const candidate = screen?.candidates?.[family] ?? (screen?.vessel_class === family ? screen : undefined);
  const forward = screen?.vessel_class === family ? screen.forward : null;
  const forwardRate = forward?.selected?.usd_day;
  const forwardActive = forward?.status === "applied";
  const forwardUnavailable = forward?.status === "missing" || forward?.status === "outside_horizon";
  const fits = candidate?.status === "FITS" || candidate?.status === "PROVISIONAL" || candidate?.status === "CALCULATED";
  const portDraftEntered = ["load", "discharge"].some(side => get(`ports.${side}.draft_limit_m`) != null);
  const vessel = (caseData.profile_source as { vessels?: Record<string, string> }).vessels?.[family];
  const specRequired = (key: string) => {
    if (currentGas) return !["dwt_mt", "dwcc_mt", "ammonia_cargo_limit_mt"].includes(key) &&
      !(key === "tank_m3" && caseData.capacity_policy === "CAP.2" &&
        get(`profiles.${family}.ammonia_cargo_limit_mt`) != null);
    if (caseData.capacity_policy === "CAP.2" &&
        ["dwt_mt", "bunkers_allowance_mt", "constants_allowance_mt", "summer_draft_m", "tpc_mt_cm"].includes(key)) return false;
    return portDraftEntered || !["summer_draft_m", "tpc_mt_cm"].includes(key);
  };
  return (
    <section className="workspace-section">
      <h2 className="font-black">Kapal dan Tarif Sewa</h2>
      <div className={cn(
        "mb-3 max-w-sm space-y-1.5",
        fits && "[&_label]:text-lg [&_label]:font-bold [&_label]:text-freight-primary"
      )}>
        {forwardActive || forwardUnavailable
          ? <Input label={`${family} (USD/hari)`} disabled
              value={forwardRate ? fmt(forwardRate, Number.isInteger(Number(forwardRate)) ? 0 : 2) : ""} change={() => undefined} />
          : field(hirePath, `${family} (USD/hari)`, true)}
        {forwardActive ? <small className="block">
          FFA {forward.selected?.contract_period ?? forward.selected?.month} · {forward.selected?.provider} · {forward.selected?.series}
          {forward.proxy && " · Proxy Ultramax"}{forward.selected?.cached && " · Data tersimpan"}
        </small> : forwardUnavailable ? <small className="block text-freight-danger" role="status">
          {forward.status === "outside_horizon" ? `Laycan di luar batas ${forward.horizon_months ?? 3} bulan untuk FFA.` :
            "Quote FFA untuk periode laycan belum tersedia."}
        </small> : <small className="block">{freightxLink ? (
          <a href={freightxLink} target="_blank" rel="noreferrer" className="underline underline-offset-2 hover:text-freight-primary">
            {sourceDescription(hirePath)}
          </a>
        ) : sourceDescription(hirePath)}</small>}
        {currentGas && vessel && <small className="block">Profil kapal · {vessel}</small>}
        {isGas && !currentGas && caseData.market_snapshot?.gas_rates?.[family] && (
          <small className="block">Fearnpulse LPG · USD {fmt(caseData.market_snapshot.gas_rates[family].value, 0)}/bulan
            {" · "}{caseData.market_snapshot.gas_rates[family].source_observed_on}</small>
        )}
      </div>
      {fits && <p className="mb-3 text-sm text-freight-muted">
        Kapasitas muat estimasi {fmt(candidate?.limit_mt, 0)} MT
        {screen?.selection_basis === "nominal_only" && " · Muatan maksimum tidak muat"}
      </p>}
      {candidate?.status === "CAPACITY_FAIL" && <p className="mb-3 text-sm text-freight-danger" role="status">
        Muatan melebihi kapasitas {family}. Batas estimasi {fmt(candidate.limit_mt, 0)} MT.
      </p>}
      {candidate?.status === "INPUT_ERROR" && <p className="mb-3 text-sm text-freight-danger" role="status">
        {isGas ? `Lengkapi spesifikasi ${family} untuk menghitung batas muat.`
          : `Periksa spesifikasi ${family} dan batas draft pelabuhan.`}
      </p>}
      {candidate?.status === "COMPATIBILITY_FAIL" && <p className="mb-3 text-sm text-freight-danger" role="status">
        Kapal atau terminal tidak sesuai untuk amonia.
      </p>}
      <details>
        <summary>Spesifikasi dan konsumsi bahan bakar</summary>
        {usesActivityRates && <p className="mb-3 text-sm text-freight-muted">Konsumsi pelabuhan mengikuti rincian pada paket kasus.</p>}
        <div className="form-grid grid grid-cols-1 gap-3.5 min-[420px]:grid-cols-2 lg:grid-cols-3 [&>*]:min-w-0">
        {fields.map(([key, label]) => field(`profiles.${family}.${key}`, label, specRequired(key)))}
        </div>
        {!isGas && <p className="mt-2 text-xs text-freight-muted">
          Alokasi bunker adalah bahan bakar di kapal. Berat nonmuatan lainnya mencakup air tawar, perbekalan, dan ballast yang tersisa.
        </p>}
      </details>
    </section>
  );
}
