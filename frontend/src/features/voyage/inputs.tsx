import type { Case, Catalog, Fields, Port } from "../../api/client";
import { Plus, Trash2 } from "lucide-react";
import { Input, PortPicker, SearchPicker, Select } from "../../components/fields";
import { Button } from "../../components/ui/button";
import { Calendar } from "./calendar";

export type Edit = (path: string, value: unknown) => void;

export const portKey = (port: Port) => JSON.stringify(port);
export const portOptions = (entries: Port[]) =>
  Object.fromEntries(entries.map((port) => [portKey(port), port.join(", ")]));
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
  const field = (path: string, title: string, optional = false) => (
    <Input
      key={path}
      label={title}
      value={get(path)}
      type="number"
      optional={optional}
      change={(value) => edit(path, value === "" ? null : value)}
    />
  );
  const options = portOptions(catalog.ports);
  for (const side of ["load", "discharge"] as const)
    options[portKey(casePort(caseData, side))] = casePort(caseData, side).join(
      ", "
    );
  const terms = Object.fromEntries(
    Object.entries(catalog.terms).map(([key, term]) => [key, term.label ?? key])
  );
  const usesCalendar = ["load", "discharge"].some((side) => get(`ports.${side}.time_basis`) === "calendar");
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
        <div className="mb-3 grid grid-cols-1 gap-3.5 min-[681px]:grid-cols-2 [&>*]:min-w-0">
          {(["load", "discharge"] as const).map((side) => (
            <PortPicker
              key={side}
              label={side === "load" ? "Pelabuhan muat" : "Pelabuhan bongkar"}
              options={options}
              value={portKey(casePort(caseData, side))}
              change={(value) => changePort(side, JSON.parse(value) as Port)}
            />
          ))}
        </div>
        <div className="mb-3.5 grid grid-cols-1 gap-3.5 min-[480px]:grid-cols-2 lg:grid-cols-4">
          <Select
            label="Komoditas"
            options={catalog.commodities}
            value={String(get("commodity"))}
            change={changeCommodity}
          />
          <Input label="Muatan nominal (MT)" type="grouped-integer" value={get("cargo_mt")}
            change={(value) => edit("cargo_mt", value || null)} />
          <Input label="Stowage factor (m³/MT)" type="number"
            value={isGas ? null : get("stowage_factor_m3_mt")}
            disabled={isGas}
            placeholder={isGas ? "Tidak berlaku" : undefined}
            change={(value) => edit("stowage_factor_m3_mt", value || null)} />
          {field("tolerance_percent", "Toleransi muatan (%)")}
        </div>
        <div className="grid grid-cols-1 gap-3.5 min-[480px]:grid-cols-2">
          {field("distance_nm", "Jarak laut (NM)")}
          {field("selling_freight_usd_mt", "Tarif jual freight (USD/MT)", true)}
        </div>
        {get("distance_nm") == null && (
          <p className="mt-2 mb-3.5 rounded-md bg-pilog-notice px-3.5 py-2.5">
            Jarak laut belum tersedia. Masukkan jarak dalam mil laut (NM).
          </p>
        )}
      </section>
      <section className="workspace-section">
        <h2 className="font-black">Operasi Pelabuhan</h2>
        <div className="mb-3 grid grid-cols-1 gap-3.5 min-[681px]:grid-cols-2 [&>*]:min-w-0">
          {(["load", "discharge"] as const).map((side) => {
            const path = `ports.${side}`;
            const calendar = get(`${path}.calendar`) as Fields;
            return (
              <div
                key={side}
                className="rounded-lg border border-pilog-line bg-pilog-canvas/45 p-3.5 sm:p-4"
              >
                <h3>{side === "load" ? "Pemuatan" : "Pembongkaran"}</h3>
                <div className="grid grid-cols-1 gap-3.5 min-[420px]:grid-cols-2 [&>*]:min-w-0">
                  {field(`${path}.rate_mt_day`, side === "load" ? "Kapasitas muat harian (MT/hari)" : "Kapasitas bongkar harian (MT/hari)")}
                  {field(`${path}.port_da_usd`, "Biaya pelabuhan (USD)")}
                  <SearchPicker
                    label="Laytime terms"
                    options={terms}
                    value={String(get(`${path}.terms`))}
                    change={(value) => edit(`${path}.terms`, value)}
                    placeholder="Pilih laytime terms"
                    search="Cari kode laytime terms"
                    empty="Terms tidak ditemukan."
                  />
                  <Select
                    label="Hitung waktu berdasarkan"
                    options={{
                      factor: "Laytime terms",
                      calendar: "Kalender operasi"
                    }}
                    value={String(get(`${path}.time_basis`))}
                    change={(value) => edit(`${path}.time_basis`, value)}
                  />
                  {field(`${path}.time_margin_percent`, "Margin waktu (%)")}
                  {field(`${path}.draft_limit_m`, "Batas draft (m)")}
                  {field(`${path}.waiting_days`, "Waktu tunggu (hari)")}
                  {field(`${path}.allowance_days`, "Waktu tambahan (hari)")}
                  {get(`${path}.time_basis`) === "calendar" && (
                    <Calendar
                      value={calendar}
                      defaults={
                        catalog.work_windows[String(get(`${path}.terms`))]
                      }
                      change={(value) => edit(`${path}.calendar`, value)}
                    />
                  )}
                </div>
              </div>
            );
          })}
        </div>
        {usesCalendar && (
          <div className="max-w-xs">
            <Input label="Awal jadwal di pelabuhan muat (UTC)" type="datetime-local"
              value={startUtc}
              change={(value) => edit("start_at", value)} />
          </div>
        )}
      </section>
      <section className="workspace-section">
        <h2 className="font-black">Bunker dan Biaya Tambahan</h2>
        <div className="mb-3 grid grid-cols-1 gap-3.5 min-[681px]:grid-cols-[repeat(auto-fit,minmax(190px,1fr))] [&>*]:min-w-0">
          {field("fuel.VLSFO.value", "Harga VLSFO (USD/MT)")}
          {field("fuel.LSMGO.value", "Harga LSMGO (USD/MT)")}
          {field("bunker_delay_days", "Waktu tambahan untuk bunkering (hari)")}
        </div>
        {marketFuel?.snapshot_status === "unavailable" ? (
          <p className="mb-3 text-sm text-pilog-muted">
            Harga bunker {marketName ? `${marketName} ` : ""}belum tersedia. Isi harga untuk menghitung freight.
          </p>
        ) : marketLink && marketFuel && (
          <p className="mb-3 text-sm text-pilog-muted">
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
          {((get("other_costs") ?? []) as Fields[]).map((line, index, rows) => (
            <div
              className="mb-3 grid grid-cols-[minmax(0,1fr)_minmax(0,0.6fr)_auto] items-end gap-2 sm:gap-3"
              key={String(line.id ?? index)}
            >
              <Input
                label="Nama biaya"
                value={line.label}
                change={(label) =>
                  edit(
                    "other_costs",
                    rows.map((row, i) =>
                      i === index ? { ...row, label } : row
                    )
                  )
                }
              />
              <Input
                label="Jumlah (USD)"
                type="number"
                value={line.amount}
                change={(amount) =>
                  edit(
                    "other_costs",
                    rows.map((row, i) =>
                      i === index ? { ...row, amount } : row
                    )
                  )
                }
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
            </div>
          ))}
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
