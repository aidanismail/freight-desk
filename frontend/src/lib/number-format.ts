// Display precision by unit. Values passed to the calculation remain unchanged.
export const inputPrecision: Record<string, number> = {
  "Summer draft (m)": 1,
  "TPC (MT/cm)": 1,
  "Kecepatan laden (knot)": 1,
  "Jarak laut (NM)": 0,
  "Muatan nominal (MT)": 0,
  "Toleransi muatan (%)": 0,
  "Kapasitas muat harian (MT/hari)": 0,
  "Kapasitas bongkar harian (MT/hari)": 0,
  "Biaya pelabuhan (USD)": 0,
  "Margin waktu (%)": 0,
  "Waktu tunggu (hari)": 1,
  "Waktu tambahan (hari)": 1,
  "Harga VLSFO (USD/MT)": 1,
  "Harga LSMGO (USD/MT)": 1,
  "Waktu tambahan untuk bunkering (hari)": 1,
  "Handysize (USD/hari)": 0,
  "Supramax (USD/hari)": 0,
  "Ultramax (USD/hari)": 0,
  "SR (USD/hari)": 0,
  "Handy SR (USD/hari)": 0,
  "Kecepatan ballast (knot)": 2,
  "Tarif sewa kedua kelas (USD/hari)": 0,
  "DWT (MT)": 0,
  "Volume palka (m³)": 0,
  "VLSFO saat berlayar (MT/hari)": 1,
  "LSMGO saat berlayar (MT/hari)": 1,
  "VLSFO di pelabuhan (MT/hari)": 1,
  "LSMGO di pelabuhan (MT/hari)": 1,
  "Alokasi berat bunker (MT)": 1,
  "Alokasi berat constants kapal (MT)": 1,
  "Jumlah (USD)": 1
};

const wholeNumber = /^\d+$/;
const localGroupedInteger = /^\d{1,3}(?:\.\d{3})+$/;
const englishGroupedInteger = /^\d{1,3}(?:,\d{3})+$/;
const decimalNumber = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i;

export function parseNumberInput(text: string, integerOnly: boolean, decimals: number): string {
  const value = text.trim();
  if (integerOnly) {
    return wholeNumber.test(value) || localGroupedInteger.test(value) || englishGroupedInteger.test(value)
      ? value.replace(/[.,]/g, "")
      : "";
  }
  if (/^[+-]?(?:\d+|\d{1,3}(?:\.\d{3})+),\d+$/.test(value))
    return value.replace(/\./g, "").replace(",", ".");
  if ((decimals === 0 || value.split(".").length > 2) && localGroupedInteger.test(value))
    return value.replace(/\./g, "");
  return decimalNumber.test(value) ? value : "";
}

// Decimal values from the API are strings. Intl can format them without converting to a float.
export function fmt(value: unknown, decimals = 2): string {
  if (typeof value !== "number" && typeof value !== "string") return "—";
  if ((typeof value === "string" && !value.trim()) || !Number.isFinite(Number(value))) return "—";
  const fractionDigits = Math.min(decimals, 2);
  const formatter = new Intl.NumberFormat("id-ID", {
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
    roundingMode: "floor"
  });
  const formatDecimal = formatter.format as (value: string | number) => string;
  return formatDecimal(value);
}
