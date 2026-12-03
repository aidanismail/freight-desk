"""I/O and case snapshots. No business arithmetic and no tender dependency."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4
from pilog_cfr_dss.models.freight_desk import (
    AMMONIA, CLASS_HIRE_FORMULAS, COMMODITIES, DRY_VESSELS, FORMULA, SCHEMA, TERMS, TERMS_VERSION,
)
from pilog_cfr_dss.calculations.freight_desk import calculate, freight_delta, validate_case_structure
from pilog_cfr_dss.sources.baltic_profiles import read_snapshot
from pilog_cfr_dss.sources.route_distance import distance
from pilog_cfr_dss.sources.fertilizer_reports import read_assessments
from pilog_cfr_dss.decisions.freight_desk import recommend
from pilog_cfr_dss.validation.numbers import unique_object
from pilog_cfr_dss.sources.freightx import benchmark_quote, latest_report, select_benchmark, snapshot_order
from pilog_cfr_dss.sources.shipandbunker import GRADES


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


def dry_profiles(root: Path):
    path = root / "data/catalogs/vessel-profiles.json"
    vessels = json.loads(path.read_text(encoding="utf-8"))["profiles"]
    baltic = read_snapshot()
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
    return profiles, provenance, baltic


def fork_with_current_dry_profiles(case, root: Path):
    """Start a new calculation from a legacy case using the current dry-bulk catalog."""
    draft = deepcopy(case)
    profiles, sources, reference = dry_profiles(root)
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


def gas_profiles(root: Path):
    path = root / "data/catalogs/gas-vessel-profiles.json"
    catalog = json.loads(path.read_text(encoding="utf-8"))
    profiles, sources = {}, {}
    for family, entry in catalog.items():
        fields = dict.fromkeys((
            "dwt_mt", "summer_draft_m", "tpc_mt_cm", "bunkers_allowance_mt", "constants_allowance_mt",
            "tank_m3", "ammonia_cargo_limit_mt", "speed_knots", "ballast_speed_knots", "sea_vlsfo_mt_day",
            "sea_lsmgo_mt_day", "ballast_vlsfo_mt_day", "ballast_lsmgo_mt_day", "port_vlsfo_mt_day",
            "port_lsmgo_mt_day", "hire_usd_day",
        ))
        fields.update(entry["spec"])
        fields.update(entry["assumptions"])
        profiles[family] = fields
        for key, value in fields.items():
            estimated = key in entry["assumptions"]
            sources[f"profiles.{family}.{key}"] = {
                "original": value,
                "status": "default_assumption" if estimated else "source_specification" if value is not None else "unavailable",
                "source": entry.get("assumptions_basis") if estimated else entry["source"],
                "sha256": entry.get("source_sha256"),
            }
    return profiles, sources, {
        "source_url": "https://navigatorgas.com/our-services/fleet/",
        "document_version": "GAS.1",
        "vessels": {family: entry["vessel"] for family, entry in catalog.items()},
        "technical_references": {family: entry["technical_reference"] for family, entry in catalog.items()},
    }


def set_commodity(case, commodity, root):
    if commodity not in COMMODITIES:
        raise ValueError("UNSUPPORTED_COMMODITY_OR_CLASS")
    previous = case["commodity"]
    case["commodity"] = commodity
    if previous != commodity:
        case.pop("vessel_choice", None)
    if (previous == AMMONIA) == (commodity == AMMONIA):
        return
    gas = commodity == AMMONIA
    drafts = case.setdefault("vessel_drafts", {})
    target = "gas" if gas else "dry"
    drafts["dry" if gas else "gas"] = {
        "profiles": case["profiles"], "profile_source": case["profile_source"],
        "formula_version": case["formula_version"], "report_snapshot": case["report_snapshot"],
        "sources": {k: v for k, v in case["sources"].items() if k.startswith("profiles.")},
    }
    draft = drafts.pop(target, None)
    if draft is None:
        profiles, sources, reference = gas_profiles(root) if gas else dry_profiles(root)
        draft = {"profiles": profiles, "profile_source": reference, "formula_version": FORMULA, "sources": sources,
                 "report_snapshot": read_assessments(root, scope=target)}
    case["sources"] = {k: v for k, v in case["sources"].items() if not k.startswith("profiles.")}
    case["sources"].update(draft["sources"])
    case.update({k: draft[k] for k in ("profiles", "profile_source", "formula_version")})
    case["report_snapshot"] = draft.get("report_snapshot") or read_assessments(root, scope=target)


def default_case(root: Path, market: dict, bunker_market=None):
    if not market:
        raise ValueError("MARKET_SNAPSHOT_REQUIRED")
    catalog_dir = root / "data/catalogs"
    voyage = json.loads((catalog_dir / "voyage-defaults.json").read_text(encoding="utf-8"))["voyages"][0]
    profiles, provenance, baltic = dry_profiles(root)
    vf = voyage["fields"]
    port_defaults = {}
    for side, name_key, rate_key in (("load", "loading_port", "loading_rate_mt_day"),
                                     ("discharge", "discharging_port", "discharge_rate_mt_day")):
        port_defaults[side] = {"name": vf[name_key], "country": "",
            "rate_mt_day": vf[rate_key], "terms": "SHINC", "time_basis": "factor",
            "draft_limit_m": None, "port_da_usd": "100000", "allowance_days": "0", "time_margin_percent": "25",
            "waiting_days": vf["waiting_days"] if side == "load" else "0",
            "calendar": {"timezone": "UTC", "holidays": []}}
    # Countries are read from the supplied port catalog, never inferred by route.
    from pilog_cfr_dss.sources.route_distance import port_catalog
    catalog = port_catalog(root)
    for port in port_defaults.values():
        matches = [country for name, country in catalog if name.casefold() == port["name"].casefold()]
        if len(matches) != 1:
            raise ValueError("DEFAULT_PORT_NOT_UNIQUE")
        port["country"] = matches[0]
    case = {"schema": SCHEMA, "formula_version": FORMULA, "terms_version": TERMS_VERSION,
        "terms_snapshot": serializable(deepcopy(TERMS)),
        "case_id": "fd_" + uuid4().hex, "currency": "USD",
        "commodity": "urea_granular", "cargo_mt": vf["cargo_mt"],
        "sf_unit": "m3/MT", "stowage_factor_m3_mt": "1.315", "tolerance_percent": "10",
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
    for side, port in port_defaults.items():
        for key in ("rate_mt_day", "waiting_days", "terms", "port_da_usd", "allowance_days", "draft_limit_m", "time_margin_percent"):
            provenance["ports." + side + "." + key] = {"original": port[key], "source":
                voyage["source_reference"] + " :: " + voyage["sheet"] if key == "rate_mt_day" or (key == "waiting_days" and side == "load")
                else "Approved planning default; port draft unknown" if key == "draft_limit_m" else "Approved planning default",
                "status": "workbook_assumption" if key == "rate_mt_day" or (key == "waiting_days" and side == "load") else "default_assumption"}
    update_route(case, root)
    apply_hire_benchmark(case, latest_report(root))
    return case


def apply_hire_benchmark(case, snapshot, *, preserve_replay=False):
    if (not snapshot or snapshot.get("provider") != "FreightX" or case["commodity"] == AMMONIA
            or case["formula_version"] not in CLASS_HIRE_FORMULAS):
        return
    case["hire_snapshot"] = snapshot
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


def update_route(case, root):
    load, discharge = case["ports"]["load"], case["ports"]["discharge"]
    try:
        ref = distance((load["name"], load["country"]), (discharge["name"], discharge["country"]),
                       catalog=root / "data/catalogs/ports.json")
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
    if target[keys[-1]] == value and not force:
        return False
    reference = deepcopy(case["sources"].get(path, {"original": deepcopy(target[keys[-1]])}))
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
    return json.dumps({"format": SCHEMA, "sha256": digest(case), "case": serializable(case)},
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
    if not isinstance(data, dict) or data.get("format") != SCHEMA or not isinstance(data.get("case"), dict):
        raise ValueError("Paket lama tidak didukung. Buat kasus Freight Desk baru; data lama tidak diubah otomatis.")
    case = data["case"]
    if digest(case) != data.get("sha256"):
        raise ValueError("CASE_PACKAGE_HASH_MISMATCH")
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
           *, refresh_bunker=None):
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
                if (derived["ports"][side]["name"], derived["ports"][side]["country"]) != tuple(chosen):
                    derived["ports"][side].update(name=chosen[0], country=chosen[1], draft_limit_m=None)
                    derived["sources"].pop(f"ports.{side}.draft_limit_m", None)
                    inherited.append(side)
                    supplied = (port_overrides or {}).get((side, *chosen), {})
                    for field, value in supplied.items():
                        if field not in ("rate_mt_day", "port_da_usd", "draft_limit_m", "terms", "waiting_days", "allowance_days", "time_basis", "calendar", "time_margin_percent"):
                            raise ValueError("INVALID_MATRIX_PORT_OVERRIDE")
                        if field == "terms":
                            select_terms(derived, side, value)
                        else:
                            override(derived, "ports." + side + "." + field, deepcopy(value))
            # The exact base uses the same recorded distance, including manual overrides.
            if inherited:
                update_route(derived, root)
                apply_hire_benchmark(derived, derived.get("hire_snapshot"))
                if refresh_bunker:
                    refresh_bunker(derived)
            try:
                result = evaluate(derived, vessel_class=family)
                scenario = result["classes"][family][quantity_basis]
                rate = scenario.get("freight_usd_mt")
                delta = freight_delta(rate, base_rate) if rate is not None and base_rate is not None else None
                indication = scenario.get("minimum_offer_usd_mt")
                indication_delta = (freight_delta(indication, base_indication)
                                    if indication is not None and base_indication is not None else None)
                cells.append({"origin": origin, "destination": destination, "rate": rate, "delta": delta,
                              "indication_delta": indication_delta, "scenario": scenario, "result": result, "inherited_ports": inherited})
            except (ValueError, KeyError) as error:
                cells.append({"origin": origin, "destination": destination, "rate": None, "delta": None,
                              "error": str(error), "inherited_ports": inherited})
    return cells
