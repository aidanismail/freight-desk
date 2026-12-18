export type Port = [string, string];
export type CommodityKind = "dry_bulk" | "liquid_bulk" | "breakbulk";
export type VesselClass = "Handysize" | "Supramax" | "Ultramax" | "SR" | "Handy SR";
export type ForwardQuote = {
  usd_day?: string;
  freight_usd_mt?: string;
  provider?: string;
  source_url?: string;
  observed_on?: string | null;
  cached?: boolean;
  delay_minutes?: number;
};
export type ForwardPoint = ForwardQuote & {
  month: string;
  series?: string;
  contract_period?: string;
  range?: { low: ForwardQuote; high: ForwardQuote };
  source_count?: number;
  fallback?: boolean;
};
export type ForwardHire = {
  status: "spot" | "applied" | "manual" | "missing" | "outside_horizon";
  points: ForwardPoint[];
  selected?: ForwardPoint;
  proxy?: boolean;
  checked_at?: string | null;
  laycan_on?: string;
  horizon_months?: number;
  source_status?: Record<string, "fetched" | "cached" | "unavailable">;
};
export type VesselScreen = {
  vessel_class: VesselClass;
  status: "FITS" | "CAPACITY_FAIL" | "INPUT_ERROR" | "CALCULATED" | "PROVISIONAL" | "COMPATIBILITY_FAIL";
  limit_mt?: string;
  selection_basis?: "full_tolerance" | "nominal_only" | "no_fit";
  candidates?: Record<string, { status: VesselScreen["status"]; limit_mt?: string | null }>;
  forward?: ForwardHire | null;
};
export type Fields = Record<string, unknown>;
export type Source = {
  status: string;
  source?: string;
  benchmark_code?: string;
  source_url?: string;
  provider?: string;
  scope?: string;
  observed_on?: string;
  description?: string;
  range_m3_mt?: [string, string];
};
export type Case = Fields & {
  case_id: string;
  case_name?: string;
  commodity_snapshot?: { code: string; name: string; kind: "dry_bulk" | "breakbulk" };
  vessel_choice?: VesselClass;
  ports: Record<
    "load" | "discharge",
    Fields & { name: string; country: string }
  >;
  profiles: Record<string, Fields>;
  sources: Record<string, Source>;
  fuel: Record<string, Fields>;
  market_snapshot?: {
    fetched_at?: string | null;
    gas_rates?: Record<string, { value: string; source_observed_on: string }>;
  };
};
export type Catalog = {
  ports: Port[];
  commodities: Record<string, string>;
  commodity_kinds: Record<string, CommodityKind>;
  reference_choices?: {
    ports: { code: string; name: string; country: string; port_code: string | null }[];
  };
  vessel_options: Record<string, VesselClass[]>;
  terms: Record<string, { label?: string }>;
  work_windows: Record<string, Record<string, number[][]>>;
};
export type Row = {
  feasible: boolean;
  status?: Exclude<VesselScreen["status"], "FITS">;
  error?: string;
  cargo_mt: string;
  freight_paying_cargo_mt?: string;
  days?: string;
  sea_days?: string;
  port_times?: Record<"load" | "discharge", { operation_days: string }>;
  total_usd?: string;
  freight_usd_mt?: string;
  payable_mt?: string;
  voyage_scope?: string;
  legs?: Record<string, { days: string; distance_nm: string; distance_basis?: string; speed_knots?: string }>;
  minimum_offer_usd_mt?: string;
  hire_rate_usd_day?: string;
  hire_usd?: string;
  bunker_usd?: string;
  vlsfo_mt?: string;
  lsmgo_mt?: string;
  port_da_usd?: string;
  commercial?: {
    surplus_usd: string;
    tce_usd_day: string;
    net_freight_revenue_usd: string;
  };
  ledger?: Fields[];
  capacity?: {
    limit_mt: string | null;
    excess_mt?: string;
    hold_utilisation_percent?: string;
    cargo_headroom_mt?: string;
    volume_required_m3?: string;
    tank_gross_m3?: string;
    usable_volume_m3?: string;
    gross_tank_utilisation_pct?: string | null;
    usable_limit_utilisation_pct?: string | null;
    requested_cargo_mt?: string;
    total_usable_utilisation_pct?: string | null;
    new_cargo_usable_utilisation_pct?: string | null;
    capacity_is_provisional?: boolean;
    binding_constraints?: string[];
    constraints?: Record<string, string | null>;
  };
};
export type Assessment = {
  product?: string;
  product_label?: string;
  publisher: string;
  label: string;
  basis: string;
  low: string;
  high: string;
  observation_date: string;
  cargo_mt?: string;
  route_scope?: "route" | "destination";
};
export type MarketContext = { prices: Assessment[]; voyages: Assessment[]; route_filtered?: boolean };
export type Evaluation = {
  case: Case;
  forked?: boolean;
  package_format: string;
  brief: string;
  market: MarketContext;
  forward?: ForwardHire | null;
  result: {
    vessel_class?: VesselClass;
    vessel_selection?: "auto" | "requested";
    eligible_vessels?: VesselClass[];
    input_sha256: string;
    recommendation: { action: string };
    classes: Record<string, Record<string, Row>>;
  };
};

export type CasePackage = { format: string; sha256: string; case: Case };

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

export async function request<T>(
  path: string,
  body?: unknown,
  file?: File
): Promise<T> {
  const headers = new Headers();
  if (!file && body !== undefined) headers.set("Content-Type", "application/json");
  const response = await fetch(`/api/v1${path}`, {
    cache: "no-store",
    headers,
    method: file || body !== undefined ? "POST" : "GET",
    body: file ?? (body !== undefined ? JSON.stringify(body) : undefined),
  });
  const value = await response.json();
  if (!response.ok) {
    throw new ApiError(response.status,
      typeof value.detail === "string"
        ? value.detail
        : "Periksa format dan isi input."
    );
  }
  return value as T;
}

export function download(value: string, name: string, type: string) {
  const url = URL.createObjectURL(new Blob([value], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
