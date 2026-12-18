import type { Case, Catalog, CommodityKind, Fields, Port } from "../../api/client";
import { Plus, Trash2 } from "lucide-react";
import { Input, PortPicker, SearchPicker } from "../../components/fields";
import { Button } from "../../components/ui/button";
import { PortOperationFields, portTimeBasis } from "./port-operation-fields";

export type Edit = (path: string, value: unknown) => void;

export const portKey = (port: Port) => JSON.stringify(port);
export function portOptions(catalog: Catalog, currentPorts: Port[]) {
  const options = Object.fromEntries([...catalog.ports, ...currentPorts].map((port) => [portKey(port), port.join(", ")]));
  const disabledOptions = new Set<string>();
  for (const port of catalog.reference_choices?.ports ?? []) {
    const key = `reference:${port.code}`;
    const name = [port.name, port.country, port.port_code].filter(Boolean).join(", ");
    options[key] = `${name} · Rute belum tersedia`;
    disabledOptions.add(key);
  }
  return { options, disabledOptions };
}

const cargoTypes: Record<CommodityKind, string> = {
  dry_bulk: "Dry Bulk",
  liquid_bulk: "Liquid Bulk",
  breakbulk: "Breakbulk"
};
export const casePort = (caseData: Case, side: "load" | "discharge"): Port => [
  caseData.ports[side].name,
  caseData.ports[side].country
];

export function Voyage({
  caseData,
  catalog,
  get,
  edit,
  changePort,
  changeCommodity
}: {
  caseData: Case;
  catalog: Catalog;
  get: (path: string) => unknown;
  edit: Edit;
  changeCommodity: (commodity: string) => void;
  changePort: (side: "load" | "discharge", newPort: Port) => void;
}) {
  const isGas = caseData.commodity === "ammonia";
  const isBreakbulk = caseData.commodity_snapshot?.kind === "breakbulk";
  const cargoKind = caseData.commodity_snapshot?.kind ?? (isGas ? "liquid_bulk" : "dry_bulk");
  const cargoOptions = Object.entries(catalog.commodities).filter(([code]) => catalog.commodity_kinds[code] === cargoKind);
  const commodities = Object.fromEntries(cargoOptions);
  if (caseData.commodity_snapshot) commodities[caseData.commodity_snapshot.code] = caseData.commodity_snapshot.name;

  function firstCargo(kind: CommodityKind) {
    const preferred = kind === "dry_bulk" ? "urea_granular" : kind === "liquid_bulk" ? "ammonia" : undefined;
    if (preferred && catalog.commodity_kinds[preferred] === kind) return preferred;
    return Object.keys(catalog.commodities).find(code => catalog.commodity_kinds[code] === kind);
  }
  const stowageSource = caseData.sources.stowage_factor_m3_mt;
  const stowageRange = stowageSource?.range_m3_mt;
  const currentGas = isGas && caseData.formula_version === "FD.5";
  const field = (path: string, title: string, optional = false, emptyValue: string | null = null) => (
    <Input
      key={path}
      label={title}
      value={get(path)}
      type="number"
      optional={optional}
      required={!optional}
      change={(value) => edit(path, value === "" ? emptyValue : value)}
    />
  );
  const ports = portOptions(catalog, [casePort(caseData, "load"), casePort(caseData, "discharge")]);
  const usesCalendar = ["load", "discharge"].some((side) =>
    get(`ports.${side}.transfer_method`) !== "fixed_days" &&
    portTimeBasis(key => get(`ports.${side}.${key}`)) === "calendar");
  const start = String(get("start_at") ?? "");
  const startUtc = /(?:Z|[+-]\d{2}:\d{2})$/.test(start) && Number.isFinite(Date.parse(start))
    ? new Date(start).toISOString().slice(0, 16)
    : start.slice(0, 16);
  const marketFuel = ["VLSFO", "LSMGO"]
    .filter((grade) => caseData.sources[`fuel.${grade}.value`]?.status !== "manual_override")
    .map((grade) => caseData.fuel[grade])
    .find((fuel) => typeof fuel?.snapshot_status === "string");
  const marketName = marketFuel?.market;
  const marketLink = typeof marketFuel?.source_reference === "string" &&
    marketFuel.source_reference.startsWith("https://shipandbunker.com/prices/") ? marketFuel.source_reference : undefined;
  return (
    <>
      <section className="workspace-section">
        <h2 className="font-black">Rute dan Muatan</h2>
        <p className="mb-3 text-xs text-freight-muted"><span className="text-freight-danger">*</span> Wajib diisi</p>
        <div className="form-grid mb-3 grid grid-cols-1 gap-3.5 min-[681px]:grid-cols-2 [&>*]:min-w-0">
          {(["load", "discharge"] as const).map((side) => (
            <PortPicker
              key={side}
              required
              label={side === "load" ? "Pelabuhan muat" : "Pelabuhan bongkar"}
              {...ports}
              value={portKey(casePort(caseData, side))}
              change={(value) => changePort(side, JSON.parse(value) as Port)}
            />
          ))}
        </div>
        <fieldset className="mb-3 flex flex-wrap gap-x-4 gap-y-2 text-sm">
          <legend className="sr-only">Jenis komoditas</legend>
          {(Object.keys(cargoTypes) as CommodityKind[]).map(kind => {
            const next = firstCargo(kind);
            return <label key={kind} className="flex cursor-pointer items-center gap-1.5 has-[:disabled]:cursor-default has-[:disabled]:opacity-50">
              <input type="radio" name="commodity-kind" value={kind} checked={cargoKind === kind}
                disabled={!next && cargoKind !== kind} className="size-3.5 accent-freight-primary"
                onChange={() => { if (next) changeCommodity(next); }} />
              {cargoTypes[kind]}
            </label>;
          })}
        </fieldset>
        <div className="form-grid mb-3.5 grid grid-cols-1 gap-3.5 min-[480px]:grid-cols-2 lg:grid-cols-4">
          <SearchPicker
            label="Komoditas"
            required
            options={commodities}
            placeholder="Pilih komoditas"
            search="Cari komoditas"
            empty="Komoditas tidak ditemukan."
            value={String(get("commodity"))}
            change={changeCommodity}
          />
          <Input label="Muatan nominal (MT)" type={currentGas ? "number" : "grouped-integer"} value={get("cargo_mt")} required
            change={(value) => edit("cargo_mt", value || null)} />
          {currentGas ? <Input label="Densitas NH₃ (MT/m³)" type="number" required exactPrecision
            value={get("gas.density_mt_m3")} change={(value) => edit("gas.density_mt_m3", value || null)} /> :
          <Input label="Stowage factor (m³/MT)" type="number" exactPrecision
            required={!isGas}
            value={isGas ? null : get("stowage_factor_m3_mt")}
            disabled={isGas}
            placeholder={isGas ? "Tidak berlaku" : undefined}
            change={(value) => edit("stowage_factor_m3_mt", value || null)} />}
          {field("tolerance_percent", "Toleransi muatan (%)")}
        </div>
        {isBreakbulk && <p className="mb-3 text-sm text-freight-muted">
          Estimasi breakbulk memakai model dry bulk. Isi stowage factor berdasarkan muatan dan kemasannya.
        </p>}
        {!isGas && !isBreakbulk && stowageSource?.status === "imsbc_upper_bound" && stowageRange && (
          <p className="mb-3 text-sm text-freight-muted">
            {stowageRange[0] === stowageRange[1] ? "Default IMSBC" : "Default dari batas atas IMSBC"} {stowageRange[1]} m³/MT.
          </p>
        )}
        {!isGas && !isBreakbulk && caseData.commodity_snapshot && stowageSource?.status === "default_assumption" && (
          <p className="mb-3 text-sm text-freight-muted">
            Stowage factor memakai asumsi Freight Desk. Sesuaikan dengan karakteristik muatan.
          </p>
        )}
        <div className="form-grid grid grid-cols-1 gap-3.5 min-[480px]:grid-cols-2">
          {field("distance_nm", "Jarak laut (NM)")}
          {field("selling_freight_usd_mt", "Tarif jual freight (USD/MT)", true)}
          {!isGas && <Input label="Tanggal awal laycan" type="date" optional
            value={get("laycan_on")} change={value => edit("laycan_on", value || null)} />}
        </div>
        {get("distance_nm") == null && (
          <p className="mt-2 mb-3.5 rounded-md bg-freight-notice px-3.5 py-2.5">
            Jarak laut belum tersedia. Masukkan jarak dalam mil laut (NM).
          </p>
        )}
      </section>
      <section className="workspace-section">
        <h2 className="font-black">Operasi Pelabuhan</h2>
        {currentGas && (["load", "discharge"] as const).some(side =>
          ["transfer_value", "port_da_usd"].some(key =>
            caseData.sources[`ports.${side}.${key}`]?.status === "default_assumption"
          )
        ) && <p className="mb-3 text-sm text-freight-muted">Nilai awal untuk estimasi. Sesuaikan dengan data terminal.</p>}
        <div className="mb-3 grid grid-cols-1 gap-3.5 min-[681px]:grid-cols-2 [&>*]:min-w-0">
          {(["load", "discharge"] as const).map((side) => {
            const path = `ports.${side}`;
            return (
              <div
                key={side}
                className="rounded-lg border border-freight-line bg-freight-canvas/45 p-3.5 sm:p-4"
              >
                <h3>{side === "load" ? "Pemuatan" : "Pembongkaran"}</h3>
                <PortOperationFields side={side} gas={currentGas} catalog={catalog}
                  get={key => get(`${path}.${key}`)} edit={(key, value) => edit(`${path}.${key}`, value)} />
              </div>
            );
          })}
        </div>
        {usesCalendar && (
          <div className="max-w-xs">
            <Input label="Awal jadwal di pelabuhan muat (UTC)" type="datetime-local"
              required
              value={startUtc}
              change={(value) => edit("start_at", value)} />
          </div>
        )}
      </section>
      <section className="workspace-section">
        <h2 className="font-black">Bunker dan Biaya Tambahan</h2>
        <div className="form-grid mb-3 grid grid-cols-1 gap-3.5 min-[681px]:grid-cols-[repeat(auto-fit,minmax(190px,1fr))] [&>*]:min-w-0">
          {field("fuel.VLSFO.value", "Harga VLSFO (USD/MT)")}
          {field("fuel.LSMGO.value", "Harga LSMGO (USD/MT)")}
          {field("bunker_delay_days", "Waktu tambahan untuk bunkering (hari)", true, "0")}
        </div>
        {marketFuel?.snapshot_status === "unavailable" ? (
          <p className="mb-3 text-sm text-freight-muted">
            Harga bunker {marketName ? `${marketName} ` : ""}belum tersedia. Isi harga untuk menghitung freight.
          </p>
        ) : marketLink && marketFuel && (
          <p className="mb-3 text-sm text-freight-muted">
            <a className="underline" href={marketLink} target="_blank" rel="noreferrer">
              Ship &amp; Bunker {String(marketName)}
            </a>
            {marketFuel.basis === "discharge" ? " · Pasar bongkar" : " · Pasar muat"}
            {typeof marketFuel.source_observed_on === "string" && " · " + marketFuel.source_observed_on}
            {marketFuel.snapshot_status === "cached" && " · Harga terakhir tersedia"}
          </p>
        )}
        <details>
          <summary>Biaya tambahan</summary>
          {((get("other_costs") ?? []) as Fields[]).map((line, index, rows) => {
            const updateCost = (key: string, value: unknown) =>
              edit("other_costs", rows.map((row, i) => i === index ? { ...row, [key]: value } : row));
            return <div key={String(line.id ?? index)}
              className="mb-3 grid grid-cols-[minmax(0,1fr)_minmax(0,0.6fr)_auto] items-end gap-2 sm:gap-3"
            >
              <Input
                label="Nama biaya"
                value={line.label}
                change={(label) => updateCost("label", label)}
              />
              <Input
                label="Jumlah (USD)"
                required
                type="number"
                value={line.amount}
                change={(amount) => updateCost("amount", amount)}
              />
              <Button
                variant="danger"
                size="icon"
                className="mb-1"
                aria-label={`Hapus biaya ${String(line.label || index + 1)}`}
                title="Hapus biaya"
                onClick={() =>
                  edit(
                    "other_costs",
                    rows.filter((_, i) => i !== index)
                  )
                }
              >
                <Trash2 aria-hidden />
              </Button>
            </div>;
          })}
          <Button
            variant="outline"
            size="sm"
            onClick={() =>
              edit("other_costs", [
                ...((get("other_costs") ?? []) as Fields[]),
                {
                  id: crypto.randomUUID(),
                  unit: "USD",
                  label: "Biaya lain",
                  amount: "0"
                }
              ])
            }
          >
            <Plus aria-hidden /> Tambah biaya
          </Button>
        </details>
      </section>
    </>
  );
}
