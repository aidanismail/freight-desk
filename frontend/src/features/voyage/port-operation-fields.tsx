import { Input, SearchPicker, Select } from "../../components/fields";
import type { Catalog, Fields } from "../../api/client";
import { Calendar } from "./calendar";

const units = { mt_day: "MT/hari", mt_hour: "MT/jam", m3_hour: "m³/jam" } as const;

export function portTimeBasis(get: (path: string) => unknown) {
  return get("time_basis") ?? (get("transfer_hours_basis") === "working" ? "calendar" : "factor");
}

export function PortOperationFields({ side, gas, catalog, get, edit }: {
  side: "load" | "discharge";
  gas: boolean;
  catalog: Catalog;
  get: (path: string) => unknown;
  edit: (path: string, value: unknown) => void;
}) {
  const method = get("transfer_method");
  const operation = side === "load" ? "muat" : "bongkar";
  const unit = units[method as keyof typeof units] ?? units.mt_day;
  const fixed = method === "fixed_days";
  const transferLabel = fixed ? `Durasi ${operation} (hari)` : unit === "MT/hari"
    ? `Kapasitas ${operation} harian (${unit})` : `Laju ${operation} (${unit})`;
  const term = String(get("terms") ?? "SHINC");
  const timeBasis = portTimeBasis(get);
  const terms = Object.fromEntries(Object.entries(catalog.terms).map(([key, value]) => [key, value.label ?? key]));
  const draft = get("draft_limit_m");
  const draftCargo = get("draft_cargo_limit_mt");
  const number = (path: string, label: string, optional = false) => (
    <Input label={label} type="number" value={get(path)} optional={optional} required={!optional}
      placeholder={optional ? "0" : undefined}
      change={value => edit(path, value || (optional ? "0" : null))} />
  );

  return (
    <div className="form-grid grid grid-cols-1 gap-3.5 min-[420px]:grid-cols-2 [&>*]:min-w-0">
      {number(gas ? "transfer_value" : "rate_mt_day", transferLabel)}
      {number("port_da_usd", "Biaya pelabuhan (USD)")}
      {!fixed && <>
        <SearchPicker label="Laytime terms" options={terms} value={term} required
          change={value => edit("terms", value)} placeholder="Pilih laytime terms"
          search="Cari kode laytime terms" empty="Terms tidak ditemukan." />
        <Select label="Hitung waktu berdasarkan" options={{ factor: "Laytime terms", calendar: "Kalender operasi" }} required
          value={String(timeBasis)} change={value => edit("time_basis", value)} />
      </>}
      {number("time_margin_percent", "Margin waktu (%)", true)}
      <Input label="Batas draft (m)" type="number" optional
        value={draft} placeholder="Belum ada data"
        description="Draft maksimum yang diizinkan pelabuhan."
        change={value => {
          const next = value || null;
          if (gas && draftCargo != null && Number(next) !== Number(draft)) edit("draft_cargo_limit_mt", null);
          edit("draft_limit_m", next);
        }} />
      {number("waiting_days", "Waktu tunggu (hari)", true)}
      {number("allowance_days", "Waktu tambahan (hari)", true)}
      {!fixed && timeBasis === "calendar" && (
        <Calendar value={(get("calendar") ?? { timezone: "UTC", holidays: [] }) as Fields}
          defaults={catalog.work_windows[term]} change={value => edit("calendar", value)} />
      )}
      {gas && (draft != null || draftCargo != null) && (
        <div className="col-span-full">
          <Input label="Maksimum muatan sesuai draft (MT)" type="number" optional
            value={draftCargo} placeholder="Belum ada data"
            description="Isi dari data kapal atau terminal. Jika kosong, kesesuaian draft belum terverifikasi."
            change={value => edit("draft_cargo_limit_mt", value || null)} />
        </div>
      )}
    </div>
  );
}
