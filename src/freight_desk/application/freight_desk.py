"""I/O and case snapshots. No business arithmetic and no tender dependency."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4
from freight_desk.models.freight_desk import (
    AMMONIA, AMMONIA_VOYAGE_SCOPE, CLASS_HIRE_FORMULAS, COMMODITIES, DRY_VESSELS, FORMULA, SCHEMA, SUPPORTED_SCHEMAS, TERMS, TERMS_VERSION,
    CAPACITY_POLICY, FULL_TOLERANCE_SELECTION, GAS_DENSITY_MT_M3, GAS_FILL_FRACTION, GAS_FORMULA, is_current_gas,
)
from freight_desk.calculations.freight_desk import calculate, freight_delta, validate_case_structure
from freight_desk.calculations.capacity import draft_capacity_scope
from freight_desk.catalogs.storage import catalog_document
from freight_desk.sources.baltic_profiles import read_snapshot
from freight_desk.sources.route_distance import distance
from freight_desk.sources.fertilizer_reports import read_assessments
from freight_desk.decisions.freight_desk import recommend
from freight_desk.validation.numbers import number, unique_object
from freight_desk.sources.freightx import benchmark_quote, latest_report, select_benchmark, snapshot_order
from freight_desk.sources.shipandbunker import GRADES


def serializable(value):
    from decimal import Decimal
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: serializable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [serializable(v) for v in value]
    return value


def canonical(value):
    return json.dumps(serializable(value), sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(value):
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def sync_bunker(case, bunker_market):
    market = bunker_market.get("market")
    for grade in GRADES:
        path = f"fuel.{grade}.value"
        if case["sources"].get(path, {}).get("status") == "manual_override":
            continue
        price = bunker_market.get("prices", {}).get(grade)
        item = {"value": price, "unit": "USD/MT", "series": f"{market} {grade}" if market else grade,
                "market": market, "basis": bunker_market.get("basis"),
                "provider": bunker_market.get("provider"), "source_reference": bunker_market.get("url"),
                "source_observed_on": bunker_market.get("observed_on"), "fetched_at": bunker_market.get("fetched_at"),
                "snapshot_status": bunker_market.get("snapshot_status", "unavailable")}
        case["fuel"][grade] = item
        case["sources"][path] = {"original": price, "source": item["source_reference"],
                                "status": "market_benchmark" if price is not None else "market_unavailable",
                                "market": market, "basis": item["basis"],
                                "observation_date": item["source_observed_on"], "fetched_at": item["fetched_at"]}


def sync_fearnpulse(case, market, *, include_legacy_bunkers=True):
    case["market_snapshot"] = deepcopy({key: value for key, value in market.items() if key != "raw_payloads"})
    if not include_legacy_bunkers:
        return
    for grade, key in (("VLSFO", "fo_price_usd_mt"), ("LSMGO", "do_price_usd_mt")):
        path = f"fuel.{grade}.value"
        if case["sources"].get(path, {}).get("status") == "manual_override":
            continue
        item = deepcopy(market["bunkers"][key])
        item.update(requested_grade=grade, proxy=True, original_value=item["value"])
        case["fuel"][grade] = item
        case["sources"][path] = {
            "original": item["value"], "source": item["source_reference"],
            "status": "market_proxy", "observation_date": item["source_observed_on"],
        }


def dry_profiles(root: Path, *, catalogs=None):
    vessels = catalog_document(root, "vessel-profiles", catalogs=catalogs)["profiles"]
    baltic = (catalogs.document("baltic_vessel_benchmarks") if catalogs is not None else read_snapshot())
    profiles = {}
    provenance = {}
    for family in DRY_VESSELS:
        code = "HS38" if family == "Handysize" else "SUP58"
        supplemental = next(p for p in vessels if p["profile_code"] == code)
        spec = baltic["profiles"][family]
        fields = {"dwt_mt": spec["dwt_mt"], "speed_knots": spec["speed_knots"],
                  "sea_vlsfo_mt_day": spec["sea_fo_mt_day"], "sea_lsmgo_mt_day": spec["sea_do_mt_day"],
                  "summer_draft_m": spec["summer_draft_m"], "grain_m3": spec["grain_m3"],
                  "tpc_mt_cm": spec["tpc_mt_cm"],
                  "port_vlsfo_mt_day": "0",
                  "port_lsmgo_mt_day": supplemental["fields"]["port_do_mt_day"],
                  "bunkers_allowance_mt": supplemental["fields"]["bunkers_allowance_mt"],
                  "constants_allowance_mt": supplemental["fields"]["constants_allowance_mt"]}
        fields["hire_usd_day"] = "13000"
        for key in ("capacity_evidence", "draft_cargo_limits", "dwcc_mt"):
            if key in spec:
                fields[key] = deepcopy(spec[key])
        profiles[family] = fields
        for key in fields:
            ref = ("Approved planning default; enter quote if market unavailable" if key == "hire_usd_day" else
                   "Approved model default: VLSFO port consumption 0" if key == "port_vlsfo_mt_day" else
                   supplemental["source_reference"] + " :: " + supplemental["sheet"] if key in (
                       "port_lsmgo_mt_day", "bunkers_allowance_mt", "constants_allowance_mt") else
                   spec.get("source_url", baltic["source_url"]) + " :: PDF page " + str(spec["page"]))
            provenance["profiles." + family + "." + key] = {"source": ref,
                "status": "default_assumption" if key in ("port_vlsfo_mt_day", "hire_usd_day") else
                          "workbook_assumption" if key in ("port_lsmgo_mt_day", "bunkers_allowance_mt", "constants_allowance_mt") else "source_specification",
                "original": fields[key], "sha256": supplemental["source_sha256"] if key in (
                    "port_lsmgo_mt_day", "bunkers_allowance_mt", "constants_allowance_mt") else None}
        provenance[f"profiles.{family}.bunkers_allowance_mt"]["coverage"] = "Planning estimate for onboard fuel"
        provenance[f"profiles.{family}.constants_allowance_mt"]["coverage"] = (
            "Planning estimate for other non-cargo deadweight, excluding separately recorded bunkers")
    return profiles, provenance, baltic


def fork_with_current_dry_profiles(case, root: Path, *, catalogs=None):
    """Start a new calculation from a legacy case using the current dry-bulk catalog."""
    draft = deepcopy(case)
    profiles, sources, reference = dry_profiles(root, catalogs=catalogs)
    previous_sources = case["sources"]
    saved_supra = case["profiles"]["Supramax"]
    recorded_supra = case["profile_source"].get("profiles", {}).get("Supramax", {})
    old_supra_dwt = recorded_supra.get("dwt_mt", saved_supra["dwt_mt"])
    supra_family = "Ultramax" if str(old_supra_dwt) == profiles["Ultramax"]["dwt_mt"] else "Supramax"
    for recorded_family, current_family in (("Handysize", "Handysize"), ("Supramax", supra_family)):
        recorded_profile = case["profiles"][recorded_family]
        for key in profiles[current_family]:
            path = f"profiles.{recorded_family}.{key}"
            value = recorded_profile.get(key)
            if key == "hire_usd_day" and key not in recorded_profile:
                path = "hire_usd_day"
                value = case.get(key)
            info = previous_sources.get(path, {})
            if info.get("status") == "manual_override":
                profiles[current_family][key] = value
                sources[f"profiles.{current_family}.{key}"] = deepcopy(info)

    draft.update(case_id="fd_" + uuid4().hex, profiles=profiles, profile_source=reference, formula_version=FORMULA)
    draft["sources"] = {key: value for key, value in draft["sources"].items() if not key.startswith("profiles.")}
    draft["sources"].update(sources)
    draft["sources"]["formula_version"] = {
        "original": case["formula_version"], "status": "catalog_upgrade",
        "source": "Profil kapal terbaru", "previous_case_id": case["case_id"],
    }
    for port in draft["ports"].values():
        port.setdefault("time_margin_percent", "0")
    snapshot = max((draft.pop("hire_snapshot", None), latest_report(root)), key=snapshot_order)
    apply_hire_benchmark(draft, snapshot)
    return draft


def gas_profiles(root: Path, *, current=False, planning=True, catalogs=None):
    catalog = catalog_document(root, "gas-vessel-profiles", catalogs=catalogs)
    if current and planning:
        catalog = {family: entry.get("planning_profile", entry) for family, entry in catalog.items()}
    profiles, sources = {}, {}
    for family, entry in catalog.items():
        fields = dict.fromkeys((
            "dwt_mt", "summer_draft_m", "tpc_mt_cm", "bunkers_allowance_mt", "constants_allowance_mt",
            "tank_m3", "ammonia_cargo_limit_mt", "speed_knots", "sea_vlsfo_mt_day",
            "sea_lsmgo_mt_day", "port_vlsfo_mt_day",
            "port_lsmgo_mt_day", "hire_usd_day",
        ))
        fields.update(entry["spec"])
        fields.update(entry["assumptions"])
        if current:
            fields.update(tank_volume_basis="geometric", usable_tank_fraction=GAS_FILL_FRACTION,
                          tank_basis_reference=entry["source"] if current and planning else None,
                          documented_limit_basis="unverified",
                          retained_heel_mt=None, dwcc_mt=None, non_cargo_allowance_mt=None,
                          weight_condition=None,
                          compatibility="unverified", compatibility_reference=None, compatibility_observed_on=None,
                          port_fuel_basis="inclusive", port_fuel_modes={}, hire_source=None, hire_observed_on=None)
            for key in ("capacity_evidence", "draft_cargo_limits"):
                if key in entry:
                    fields[key] = deepcopy(entry[key])
        profiles[family] = fields
        for key, value in fields.items():
            estimated = key in entry["assumptions"]
            sources[f"profiles.{family}.{key}"] = {
                "original": value,
                "status": ("default_assumption" if estimated or key in ("tank_volume_basis", "usable_tank_fraction", "port_fuel_basis")
                           else "source_specification" if key in entry["spec"] else "unavailable"),
                "source": entry.get("assumptions_basis") if estimated else entry["source"],
                "sha256": entry.get("source_sha256"),
            }
        if current:
            sources[f"profiles.{family}.usable_tank_fraction"].update(
                basis_status="planning_estimate", basis_condition="NH3 at the case density",
                source="Freight Desk provisional volume fraction; vessel loading documentation pending")
    return profiles, sources, {
        "source_url": "https://navigatorgas.com/our-services/fleet/",
        "document_version": "GAS.3" if current and planning else "GAS.2" if current else "GAS.1",
        "vessels": {family: entry["vessel"] for family, entry in catalog.items()},
        "technical_references": {family: entry["technical_reference"] for family, entry in catalog.items()},
    }


def apply_gas_hire_estimates(case, root):
    """Use a dated LPG class proxy in USD/day and retain manually entered hire."""
    if not is_current_gas(case):
        return
    seeds = sorted((root / "data/market_snapshots/fearnpulse").glob("gas_*.json"), reverse=True)
    saved = json.loads(seeds[0].read_text(encoding="utf-8")).get("gas_rates", {}) if seeds else {}
    observed = case.get("market_snapshot", {}).get("gas_rates", {})
    for family, profile in case["profiles"].items():
        path = f"profiles.{family}.hire_usd_day"
        previous = case["sources"].get(path, {})
        if previous.get("status") == "manual_override" or (
                profile.get("hire_usd_day") is not None and previous.get("status") != "gas_market_proxy"):
            continue
        choices = [rates[family] for rates in (saved, observed) if family in rates and
                   rates[family].get("unit") == "USD/month" and rates[family].get("source_observed_on")]
        if not choices:
            continue
        quote = max(choices, key=lambda item: item["source_observed_on"])
        if (previous.get("observed_on") or "") > quote["source_observed_on"]:
            continue
        monthly = number(quote["value"], "Fearnpulse LPG hire")
        if monthly <= 0:
            continue
        daily = str((monthly / Decimal(30)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        profile.update(hire_usd_day=daily, hire_source="Fearnpulse LPG · benchmark kelas, 30 hari/bulan",
                       hire_observed_on=quote["source_observed_on"])
        case["sources"][path] = {
            "original": daily, "status": "gas_market_proxy", "provider": "Fearnpulse / Fearnleys",
            "series": quote["series"], "observed_on": quote["source_observed_on"],
            "source": quote["source_reference"], "unit": "USD/day",
            "monthly_usd": quote["value"], "days_per_month": 30,
        }


def gas_terminal(port, planning=None):
    planning = planning or {}
    return {key: port[key] for key in ("name", "country")} | {
        "transfer_method": "mt_day", "transfer_value": planning.get("rate_mt_day"), "transfer_hours_basis": "elapsed",
        "terms": planning.get("terms", "SHINC"), "time_basis": planning.get("time_basis", "factor"),
        "time_margin_percent": planning.get("time_margin_percent", "0"),
        "port_da_usd": planning.get("port_da_usd"), "draft_limit_m": None, "draft_cargo_limit_mt": None,
        "waiting_days": planning.get("waiting_days", "0"), "preparation_days": None,
        "allowance_days": planning.get("allowance_days", "0"),
        "compatibility": "unverified", "compatibility_reference": None, "compatibility_observed_on": None,
        "terminal_reference": None, "timezone": None, "calendar": {"timezone": "UTC", "holidays": []},
    }


def gas_planning_sources(ports):
    return {f"ports.{side}.{key}": {"original": port[key], "status": "default_assumption",
                                   "source": "Preset perencanaan Voyage Estimate dan default Freight Desk"}
            for side, port in ports.items() for key in ("transfer_value", "port_da_usd", "terms", "time_basis",
                                                       "time_margin_percent", "waiting_days", "allowance_days")}


def fill_ammonia_planning_defaults(case, root, *, catalogs=None):
    """Fill missing data on a working case, keeping edits and vessel data together."""
    if not is_current_gas(case):
        raise ValueError("CURRENT_AMMONIA_CASE_REQUIRED")
    profiles, sources, reference = gas_profiles(root, current=True, catalogs=catalogs)
    existing_reference = case["profile_source"]
    vessels = existing_reference.setdefault("vessels", {})
    details = existing_reference.setdefault("technical_references", {})
    for family, profile in case["profiles"].items():
        prefix = f"profiles.{family}."
        defaults = profiles[family]
        name = vessels.get(family)
        hire_fields = {"hire_usd_day", "hire_source", "hire_observed_on"}
        if family == "Handy SR" and name == "Navigator Yauza":
            # A vessel profile is indivisible. Upgrade only the untouched catalog profile.
            technical_fields = set(defaults) - hire_fields
            hire_status = case["sources"].get(prefix + "hire_usd_day", {}).get("status")
            if (str(profile.get("tank_m3")) not in {"22000", "22000.0", "22000.000"}
                    or (profile.get("hire_usd_day") is not None and hire_status != "gas_market_proxy")
                    or any(port.get("draft_cargo_limit_mt") is not None for port in case["ports"].values())
                    or any(profile.get(key) is not None for key in
                           ("dwt_mt", "dwcc_mt", "ammonia_cargo_limit_mt", "retained_heel_mt",
                            "non_cargo_allowance_mt", "compatibility_reference", "weight_condition",
                            "speed_knots", "sea_vlsfo_mt_day", "sea_lsmgo_mt_day",
                            "port_vlsfo_mt_day", "port_lsmgo_mt_day"))
                    or profile.get("compatibility") not in (None, "unverified")
                    or profile.get("port_fuel_modes")
                    or any(case["sources"].get(prefix + key, {}).get("status") == "manual_override"
                           for key in technical_fields)):
                continue
            for key in technical_fields:
                profile[key] = defaults[key]
                case["sources"][prefix + key] = sources[prefix + key]
            vessels[family] = reference["vessels"][family]
            details[family] = reference["technical_references"][family]
            existing_reference["document_version"] = reference["document_version"]
        elif name == reference["vessels"][family]:
            for key, value in defaults.items():
                path = prefix + key
                if (value is not None and profile.get(key) is None
                        and case["sources"].get(path, {}).get("status") != "manual_override"):
                    profile[key] = value
                    case["sources"][path] = sources[path]

    planning = charter_defaults(case, root, catalogs=catalogs)
    for side, port in case["ports"].items():
        defaults = gas_terminal(port, planning[side])
        defaults_sources = gas_planning_sources({side: defaults})
        for key in ("transfer_value", "port_da_usd", "waiting_days", "allowance_days", "time_margin_percent"):
            path = f"ports.{side}.{key}"
            if key == "transfer_value" and port.get("transfer_method") not in (None, "mt_day"):
                continue
            if port.get(key) is None and case["sources"].get(path, {}).get("status") != "manual_override":
                port[key] = defaults[key]
                case["sources"][path] = defaults_sources[path]
    apply_gas_hire_estimates(case, root)
    return case


def gas_settings():
    return {"density_mt_m3": GAS_DENSITY_MT_M3, "density_source": "Asumsi densitas perencanaan",
            "density_condition": None, "voyage_scope": AMMONIA_VOYAGE_SCOPE,
            "payable_basis": "loaded", "payable_mt": None, "delivered_mt": None,
            "bunker_stage": "before_laden",
            "laden": {"distance_basis": "route", "sea_margin_percent": "0", "speed_knots": None}}


def charter_defaults(case, root, *, catalogs=None):
    workbook = (case.get("workbook_source") or
                catalog_document(root, "voyage-defaults", catalogs=catalogs)["voyages"][0])
    voyage = workbook["fields"]
    return {side: dry_terminal(case["ports"][side], voyage[rate], voyage["waiting_days"] if side == "load" else "0")
            for side, rate in (("load", "loading_rate_mt_day"), ("discharge", "discharge_rate_mt_day"))}


def dry_terminal(port, rate, waiting):
    return {key: port[key] for key in ("name", "country")} | {
        "rate_mt_day": rate, "terms": "SHINC", "time_basis": "factor", "draft_limit_m": None,
        "port_da_usd": "100000", "allowance_days": "0", "time_margin_percent": "0",
        "waiting_days": waiting, "calendar": {"timezone": "UTC", "holidays": []}}


DRY_ONLY_FIELDS = ("sf_unit", "stowage_factor_m3_mt", "hire_usd_day")
DEFAULT_STOWAGE_FACTOR = "1.315"
MODE_FIELDS = ("ports", "gas", "cargo_mt", "bunker_delay_days", "other_costs", "selling_freight_usd_mt", *DRY_ONLY_FIELDS)


def mode_source(key):
    return key.startswith(("profiles.", "ports.", "gas.")) or key in MODE_FIELDS


def apply_stowage_default(case, cargo):
    path = "stowage_factor_m3_mt"
    source = {"source": "Freight Desk planning default", "unit": "m3/MT", "status": "default_assumption"}
    value = DEFAULT_STOWAGE_FACTOR
    if cargo["kind"] == "breakbulk":
        value = None
        source.update(source="Breakbulk estimate using the dry-bulk model", status="manual_input_required")
    elif cargo["sf_max_m3_mt"] is not None:
        value = str(cargo["sf_max_m3_mt"])
        source.update(status="imsbc_upper_bound", source=cargo["reference"], provider=cargo["provider"],
                      edition=cargo["edition"], source_record_id=cargo["source_record_id"],
                      observed_on=cargo["observed_on"].isoformat() if cargo["observed_on"] else None,
                      range_m3_mt=[str(cargo["sf_min_m3_mt"]), value])
    case[path] = value
    case["sources"][path] = {**source, "original": value}


def set_commodity(case, commodity, root, *, catalogs=None):
    if not isinstance(commodity, str):
        raise ValueError("UNSUPPORTED_COMMODITY_OR_CLASS")
    previous = case["commodity"]
    if previous == commodity:
        return
    cargo = catalogs.commodity_defaults(commodity) if catalogs is not None and commodity != AMMONIA else None
    if commodity not in COMMODITIES and cargo is None:
        raise ValueError("UNSUPPORTED_COMMODITY_OR_CLASS")
    case["commodity"] = commodity
    case.pop("vessel_choice", None)
    case.pop("commodity_snapshot", None)
    if commodity not in COMMODITIES:
        case["commodity_snapshot"] = {"code": commodity, "name": cargo["name"], "kind": cargo["kind"]}
    if (previous == AMMONIA) == (commodity == AMMONIA):
        if cargo is not None:
            apply_stowage_default(case, cargo)
        return
    gas = commodity == AMMONIA
    drafts = case.setdefault("vessel_drafts", {})
    target = "gas" if gas else "dry"
    drafts["dry" if gas else "gas"] = {
        "commodity": previous,
        "profiles": case["profiles"], "profile_source": case["profile_source"],
        "formula_version": case["formula_version"], "report_snapshot": case["report_snapshot"],
        "sources": {k: v for k, v in case["sources"].items() if mode_source(k)},
        "operations": {key: case[key] for key in MODE_FIELDS if key in case},
    }
    draft = drafts.pop(target, None)
    current_ports = case["ports"]
    if draft is None:
        profiles, sources, reference = (gas_profiles(root, current=True, catalogs=catalogs) if gas else
                                        dry_profiles(root, catalogs=catalogs))
        planning = charter_defaults(case, root, catalogs=catalogs)
        operations = {"ports": {side: gas_terminal(port, port) for side, port in planning.items()}
                      if gas else planning, "bunker_delay_days": "0",
                      "other_costs": [], "selling_freight_usd_mt": None}
        if gas:
            operations["gas"] = gas_settings()
            sources.update(gas_planning_sources(operations["ports"]))
        cargo_source = case["sources"].get("cargo_mt", {})
        if gas and cargo_source.get("status") == "workbook_assumption" and case.get("cargo_mt") == cargo_source.get("original"):
            operations["cargo_mt"] = "3000"
            sources["cargo_mt"] = {"original": "3000", "status": "default_assumption",
                                   "source": "Contoh parcel SR dari handover amonia"}
        elif cargo_source:
            sources["cargo_mt"] = cargo_source
        draft = {"profiles": profiles, "profile_source": reference, "formula_version": GAS_FORMULA if gas else FORMULA,
                 "sources": sources, "operations": operations, "report_snapshot": read_assessments(root, scope=target)}
    case["sources"] = {k: v for k, v in case["sources"].items() if not mode_source(k)}
    case["sources"].update(draft["sources"])
    case.update({k: draft[k] for k in ("profiles", "profile_source", "formula_version")})
    case.pop("gas", None)
    operations = draft.get("operations", {})
    case.update(operations)
    if is_current_gas(case):
        for key in DRY_ONLY_FIELDS:
            case.pop(key, None)
    elif not gas:
        for key, value in zip(DRY_ONLY_FIELDS, ("m3/MT", DEFAULT_STOWAGE_FACTOR, "13000")):
            case.setdefault(key, value)
        if cargo is not None and draft.get("commodity") != commodity:
            apply_stowage_default(case, cargo)
    for side, port in current_ports.items():
        change_case_port(case, side, (port["name"], port["country"]), root=root, catalogs=catalogs)
    case["report_snapshot"] = draft.get("report_snapshot") or read_assessments(root, scope=target)
    apply_gas_hire_estimates(case, root)


def change_case_port(case, side, chosen, *, root=None, catalogs=None):
    current = case["ports"][side]
    if chosen == (current["name"], current["country"]):
        return False
    if is_current_gas(case):
        planning = charter_defaults(case, root, catalogs=catalogs)[side] if root is not None else None
        case["ports"][side] = gas_terminal({"name": chosen[0], "country": chosen[1]}, planning)
        for key in tuple(case["sources"]):
            if key.startswith(f"ports.{side}."):
                del case["sources"][key]
        if planning is not None:
            case["sources"].update(gas_planning_sources({side: case["ports"][side]}))
    else:
        current.update(name=chosen[0], country=chosen[1], draft_limit_m=None)
        case["sources"].pop(f"ports.{side}.draft_limit_m", None)
    clear_stale_draft_limits(case)
    return True


def clear_stale_draft_limits(case, pending=()):
    if case.get("capacity_policy") != CAPACITY_POLICY:
        return
    for side, port in case["ports"].items():
        scope = port.get("draft_capacity_scope") or {}
        family = scope.get("family") if isinstance(scope, dict) else None
        if (side not in pending and (port.get("draft_cargo_limit_mt") is not None or scope)
                and (family not in case["profiles"] or scope != draft_capacity_scope(case, family, side))):
            port.pop("draft_capacity_scope", None)
            port["draft_cargo_limit_mt"] = None
            case["sources"].pop(f"ports.{side}.draft_cargo_limit_mt", None)


def fork_current_gas(case, root, *, fill_defaults=True, catalogs=None):
    if case["commodity"] != AMMONIA or case["formula_version"] not in (FORMULA, GAS_FORMULA):
        raise ValueError("LEGACY_AMMONIA_CASE_REQUIRED")
    draft = deepcopy(case)
    if is_current_gas(draft):
        draft["sources"]["case_id"] = {"status": "explicit_upgrade", "source": "Paket kasus amonia",
                                        "original": case["case_id"], "input_sha256": digest(case)}
        draft["case_id"] = "fd_" + uuid4().hex
        if draft["gas"].get("voyage_scope") != AMMONIA_VOYAGE_SCOPE:
            draft["sources"]["gas.voyage_scope"] = {"status": "updated_policy", "source": "Basis satu arah Freight Desk",
                                                       "original": draft["gas"].get("voyage_scope")}
        draft["gas"]["voyage_scope"] = AMMONIA_VOYAGE_SCOPE
        for key in ("positioning", "return", "scope_reference"):
            draft["gas"].pop(key, None)
        for family, profile in draft["profiles"].items():
            for key in tuple(profile):
                if key.startswith("ballast_"):
                    del profile[key]
                    draft["sources"].pop(f"profiles.{family}.{key}", None)
        for key in tuple(draft["sources"]):
            if key == "gas.scope_reference" or key.startswith(("gas.positioning.", "gas.return.")):
                del draft["sources"][key]
        return fill_ammonia_planning_defaults(draft, root, catalogs=catalogs) if fill_defaults else draft
    profiles, sources, reference = gas_profiles(root, current=True, planning=False, catalogs=catalogs)
    for family, profile in draft["profiles"].items():
        for key, value in profile.items():
            if key in profiles[family]:
                profiles[family][key] = value
                path = f"profiles.{family}.{key}"
                sources[path] = draft["sources"].get(path, {"original": value, "status": "historical_replay"})
    draft["sources"] = {key: val for key, val in draft["sources"].items() if not mode_source(key)}
    draft["sources"].update(sources)
    draft["sources"]["formula_version"] = {"status": "explicit_upgrade", "source": FORMULA,
                                             "original": case["case_id"], "input_sha256": digest(case)}
    ports = {side: gas_terminal(port, port) for side, port in charter_defaults(draft, root, catalogs=catalogs).items()}
    draft["sources"].update(gas_planning_sources(ports))
    draft.update(case_id="fd_" + uuid4().hex, formula_version=GAS_FORMULA, profiles=profiles,
                 profile_source=reference, gas=gas_settings(), bunker_delay_days="0", other_costs=[],
                 ports=ports)
    draft.pop("vessel_choice", None)
    for key in DRY_ONLY_FIELDS:
        draft.pop(key, None)
    return fill_ammonia_planning_defaults(draft, root, catalogs=catalogs)


def default_case(root: Path, market: dict, bunker_market=None, *, catalogs=None):
    if not market:
        raise ValueError("MARKET_SNAPSHOT_REQUIRED")
    voyage = catalog_document(root, "voyage-defaults", catalogs=catalogs)["voyages"][0]
    profiles, provenance, baltic = dry_profiles(root, catalogs=catalogs)
    vf = voyage["fields"]
    port_defaults = {}
    for side, name_key, rate_key in (("load", "loading_port", "loading_rate_mt_day"),
                                     ("discharge", "discharging_port", "discharge_rate_mt_day")):
        port_defaults[side] = dry_terminal({"name": vf[name_key], "country": ""}, vf[rate_key],
                                           vf["waiting_days"] if side == "load" else "0")
    from freight_desk.sources.route_distance import port_catalog
    route_snapshot = catalogs.routing_snapshot() if catalogs is not None else None
    catalog = port_catalog(root, snapshot=route_snapshot)
    approved_ports = catalogs.document("default-route-ports") if catalogs is not None else None
    for port in port_defaults.values():
        matches = [country for name, country in catalog if name.casefold() == port["name"].casefold()
                   and (approved_ports is None or country == approved_ports.get(port["name"]))]
        if len(matches) != 1:
            raise ValueError("DEFAULT_PORT_NOT_UNIQUE")
        port["country"] = matches[0]
    case = {"schema": SCHEMA, "formula_version": FORMULA, "capacity_policy": CAPACITY_POLICY, "terms_version": TERMS_VERSION,
        "vessel_selection_policy": FULL_TOLERANCE_SELECTION,
        "terms_snapshot": serializable(deepcopy(TERMS)),
        "case_id": "fd_" + uuid4().hex, "currency": "USD",
        "commodity": "urea_granular", "cargo_mt": vf["cargo_mt"],
        "sf_unit": "m3/MT", "stowage_factor_m3_mt": DEFAULT_STOWAGE_FACTOR, "tolerance_percent": "10",
        "commission_fraction": "0", "hire_usd_day": "13000", "bunker_delay_days": "0",
        "selling_freight_usd_mt": None, "other_costs": [], "ports": port_defaults,
        "start_at": datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(),
        "distance_nm": None, "profiles": profiles, "sources": provenance,
        "report_snapshot": read_assessments(root, scope="dry"),
        "workbook_source": voyage, "profile_source": baltic,
        "fuel": {}}
    legacy_bunkers = bunker_market is None and bool(market.get("bunkers"))
    sync_fearnpulse(case, market, include_legacy_bunkers=legacy_bunkers)
    if not legacy_bunkers:
        sync_bunker(case, bunker_market or {})
    for key, value in case.items():
        if isinstance(value, (str, type(None))) and key not in ("schema", "case_id"):
            provenance[key] = {"original": value, "source": "Approved case default", "status": "default_assumption"}
    provenance["cargo_mt"] = {"original": case["cargo_mt"],
        "source": voyage["source_reference"] + " :: " + voyage["sheet"],
        "status": "workbook_assumption", "sha256": voyage["source_sha256"]}
    provenance["hire_usd_day"] = {"original": "13000", "source": "Legacy FD.1/FD.2 only; FD.3 uses hire per class", "status": "legacy_unused"}
    if catalogs is not None and (cargo := catalogs.commodity_defaults(case["commodity"])) is not None:
        apply_stowage_default(case, cargo)
    for side, port in port_defaults.items():
        for key in ("rate_mt_day", "waiting_days", "terms", "port_da_usd", "allowance_days", "draft_limit_m", "time_margin_percent"):
            provenance["ports." + side + "." + key] = {"original": port[key], "source":
                voyage["source_reference"] + " :: " + voyage["sheet"] if key == "rate_mt_day" or (key == "waiting_days" and side == "load")
                else "Approved planning default; port draft unknown" if key == "draft_limit_m" else "Approved planning default",
                "status": "workbook_assumption" if key == "rate_mt_day" or (key == "waiting_days" and side == "load") else "default_assumption"}
    update_route(case, root, snapshot=route_snapshot)
    apply_hire_benchmark(case, latest_report(root))
    return case


def apply_hire_benchmark(case, snapshot, *, preserve_replay=False):
    if (not snapshot or snapshot.get("provider") != "FreightX" or case["commodity"] == AMMONIA
            or case["formula_version"] not in CLASS_HIRE_FORMULAS):
        return
    case["hire_snapshot"] = {key: value for key, value in snapshot.items() if key != "ffa_curve"}
    for family, profile in case["profiles"].items():
        path = f"profiles.{family}.hire_usd_day"
        source = case["sources"].get(path, {})
        status = source.get("status")
        if status == "manual_override" or (preserve_replay and (
                status == "historical_replay" or source.get("provider") == "FIS")):
            continue
        # FD.3 cases named the 63,500 DWT profile Supramax.
        market_family = "Ultramax" if case["formula_version"] == "FD.3" and family == "Supramax" else family
        selected = select_benchmark(snapshot, market_family, case["ports"]["load"], case["ports"]["discharge"])
        if selected is None:
            continue
        code, scope, reason = selected
        item = benchmark_quote(snapshot, code)
        if item is None:
            continue
        profile["hire_usd_day"] = item["value"]
        case["sources"][path] = {
            "status": "market_benchmark", "provider": snapshot["provider"], "benchmark_code": code,
            "scope": scope, "description": reason, "original": item["value"], "unit": item["unit"],
            "observed_on": snapshot["observed_on"], "fetched_at": snapshot["fetched_at"],
            "source_sha256": snapshot["source_sha256"], "source_url": snapshot["source_url"],
            "basis_dwt_mt": item.get("basis_dwt_mt"),
        }


def update_route(case, root, *, snapshot=None):
    load, discharge = case["ports"]["load"], case["ports"]["discharge"]
    try:
        ref = distance((load["name"], load["country"]), (discharge["name"], discharge["country"]),
                       catalog=root / "data/catalogs/ports.json", snapshot=snapshot)
        case["distance_nm"] = ref["value"]
        case["sources"]["distance_nm"] = ref
    except ValueError:
        case["distance_nm"] = None
        case["sources"]["distance_nm"] = {"status": "unavailable", "source": "Manual distance required"}


def override(case, path, value, *, force=False):
    keys = path.split(".")
    target = case
    for key in keys[:-1]:
        target = target[key]
    original = target.get(keys[-1])
    if original == value and not force:
        return False
    reference = deepcopy(case["sources"].get(path, {"original": deepcopy(original)}))
    reference.update(status="manual_override", overridden_at=datetime.now(timezone.utc).isoformat())
    case["sources"][path] = reference
    target[keys[-1]] = value
    return True


def evaluate(case, *, vessel_class=None):
    frozen = deepcopy(case)
    result = calculate(frozen, vessel_class=vessel_class)
    if vessel_class == "auto":
        frozen.pop("vessel_choice", None)
    elif vessel_class is not None:
        frozen["vessel_choice"] = vessel_class
    result["recommendation"] = recommend(result)
    result.update(case_id=frozen["case_id"], input_sha256=digest(frozen),
                  calculated_at=datetime.now(timezone.utc).isoformat(), case=frozen)
    return result


def select_terms(case, side, code):
    """Only an explicit selection of a new option upgrades a legacy catalog."""
    if code not in TERMS or side not in ("load", "discharge"):
        raise ValueError("INVALID_PORT_TERMS")
    if code not in case["terms_snapshot"]:
        old_version = case["terms_version"]
        case["terms_version"] = TERMS_VERSION
        case["terms_snapshot"] = serializable(deepcopy(TERMS))
        case["sources"]["terms_version"] = {
            "original": old_version, "status": "catalog_upgrade_on_user_selection",
            "source": TERMS[code]["source"]}
    return override(case, "ports." + side + ".terms", code)


def export_case(case):
    return json.dumps({"format": case["schema"], "sha256": digest(case), "case": serializable(case)},
                      ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")


def case_name(value):
    if not isinstance(value, str) or len(value.strip()) > 100 or any(ord(char) < 32 for char in value):
        raise ValueError("Nama kasus maksimal 100 karakter dan harus dalam satu baris.")
    return value.strip()


def import_case(raw):
    if len(raw) > 10_000_000:
        raise ValueError("CASE_PACKAGE_TOO_LARGE")
    data = json.loads(raw, object_pairs_hook=unique_object,
                      parse_constant=lambda x: (_ for _ in ()).throw(ValueError("INVALID_JSON_NUMBER")))
    if (not isinstance(data, dict) or data.get("format") not in SUPPORTED_SCHEMAS
            or not isinstance(data.get("case"), dict)):
        raise ValueError("Paket lama tidak didukung. Buat kasus Freight Desk baru; data lama tidak diubah otomatis.")
    case = data["case"]
    if digest(case) != data.get("sha256"):
        raise ValueError("CASE_PACKAGE_HASH_MISMATCH")
    if case.get("schema") != data["format"]:
        raise ValueError("CASE_PACKAGE_SCHEMA_MISMATCH")
    case.pop("risk_assessment", None)
    if "case_name" in case:
        case_name(case["case_name"])
    for field in ("sources", "market_snapshot", "report_snapshot", "profile_source"):
        if not isinstance(case.get(field), dict):
            raise ValueError("INVALID_CASE_METADATA:" + field)
    if not all(isinstance(v, dict) for v in case["sources"].values()):
        raise ValueError("INVALID_CASE_SOURCES")
    required = {"market_snapshot": ("tc_rates", "bunkers", "fetched_at"),
                "report_snapshot": ("records", "errors"),
                "profile_source": ("source_url", "document_version")}
    for field, keys in required.items():
        if not all(key in case[field] for key in keys):
            raise ValueError("INCOMPLETE_CASE_METADATA:" + field)
    validate_case_structure(case)
    migrate_hire_provenance(case)
    if case.get("formula_version") == "FD.1":
        case = deepcopy(case)
        case["formula_version"] = "FD.2"
        for side in ("load", "discharge"):
            case["ports"][side]["time_margin_percent"] = "0"
            case["sources"]["ports." + side + ".time_margin_percent"] = {
                "original": "0", "status": "migration_default",
                "source": "Paket FD.1: margin waktu tidak diterapkan"}
        case["sources"]["formula_version"] = {"original": "FD.1", "status": "migrated",
            "source": "Paket diverifikasi sebelum migrasi; margin 0% mempertahankan hasil"}
        validate_case_structure(case)
    return case


def migrate_hire_provenance(case):
    """Keep frozen values and retire metadata from the former online provider."""
    if case.pop("kobc_snapshot", None) is None:
        return
    for family in case["profiles"]:
        path = f"profiles.{family}.hire_usd_day"
        source = case["sources"].get(path, {})
        case["sources"][path] = {
            "status": "manual_override" if source.get("status") == "manual_override" else "historical_replay",
            "original": case["profiles"][family].get("hire_usd_day"),
            "source": "Paket kasus historis", "observed_on": source.get("observed_on"),
        }


def matrix(base, origins, destinations, family, root, quantity_basis="nominal", port_overrides=None,
           *, refresh_bunker=None, route_snapshot=None):
    if len(origins) * len(destinations) > 25:
        raise ValueError("MATRIX_MAX_25_CELLS")
    reference = calculate(base, vessel_class=family)["classes"][family][quantity_basis]
    base_rate = reference.get("freight_usd_mt")
    base_indication = reference.get("minimum_offer_usd_mt")
    cells = []
    for destination in destinations:
        for origin in origins:
            derived = deepcopy(base)
            inherited = []
            for side, chosen in (("load", origin), ("discharge", destination)):
                if change_case_port(derived, side, tuple(chosen)):
                    inherited.append(side)
            for side, chosen in (("load", origin), ("discharge", destination)):
                if side in inherited:
                    supplied = (port_overrides or {}).get((side, *chosen), {})
                    for field, value in supplied.items():
                        allowed = (set(derived["ports"][side]) - {"name", "country"} if is_current_gas(derived) else
                                   {"rate_mt_day", "port_da_usd", "draft_limit_m", "terms", "waiting_days",
                                    "allowance_days", "time_basis", "calendar", "time_margin_percent"})
                        if field not in allowed:
                            raise ValueError("INVALID_MATRIX_PORT_OVERRIDE")
                        if field == "terms":
                            select_terms(derived, side, value)
                        else:
                            override(derived, "ports." + side + "." + field, deepcopy(value))
                    if (derived.get("capacity_policy") == CAPACITY_POLICY and
                            supplied.get("draft_cargo_limit_mt") is not None):
                        derived["ports"][side]["draft_capacity_scope"] = draft_capacity_scope(derived, family, side)
            # The exact base uses the same recorded distance, including manual overrides.
            if inherited:
                update_route(derived, root, snapshot=route_snapshot)
                apply_hire_benchmark(derived, derived.get("hire_snapshot"))
                if refresh_bunker:
                    refresh_bunker(derived)
            try:
                result = evaluate(derived, vessel_class=family)
                scenario = result["classes"][family][quantity_basis]
                rate = scenario.get("freight_usd_mt")
                needs_review = is_current_gas(base)
                comparable = (not needs_review or
                              reference["status"] == scenario["status"] == "CALCULATED")
                delta = freight_delta(rate, base_rate) if comparable and rate is not None and base_rate is not None else None
                indication = scenario.get("minimum_offer_usd_mt")
                indication_delta = (freight_delta(indication, base_indication)
                                    if comparable and indication is not None and base_indication is not None else None)
                cells.append({"origin": origin, "destination": destination, "rate": rate, "delta": delta,
                              "indication_delta": indication_delta, "scenario": scenario, "result": result,
                              "inherited_ports": [] if is_current_gas(base) else inherited,
                              **({"comparable": comparable} if needs_review else {})})
            except (ValueError, KeyError) as error:
                cells.append({"origin": origin, "destination": destination, "rate": None, "delta": None,
                              "error": str(error), "inherited_ports": inherited})
    return cells
