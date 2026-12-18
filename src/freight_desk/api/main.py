"""FastAPI entry point. Serve the Vite build alongside the calculation API."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from functools import lru_cache
from os import environ
from pathlib import Path
from re import fullmatch
from threading import Lock
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from freight_desk.api.catalog_access import catalog_access

from freight_desk.application.freight_desk import (
    apply_gas_hire_estimates, apply_hire_benchmark, case_name, change_case_port, clear_stale_draft_limits, default_case, evaluate, export_case,
    fill_ammonia_planning_defaults, fork_current_gas,
    fork_with_current_dry_profiles, import_case, matrix,
    override, select_terms, serializable, set_commodity, sync_bunker, sync_fearnpulse, update_route,
)
from freight_desk.calculations.ammonia import gas_density
from freight_desk.calculations.capacity import draft_capacity_scope
from freight_desk.calculations.forward_hire import FORWARD_HORIZON_MONTHS, forward_hire, laycan_date
from freight_desk.calculations.freight_desk import calculate, forward_freight_curve, quantities, screen_vessel
from freight_desk.calculations.port_time import working_windows
from freight_desk.catalogs.records import Dataset
from freight_desk.catalogs.storage import CatalogUnavailable, PostgresCatalog
from freight_desk.models.freight_desk import (
    AMMONIA, AMMONIA_VOYAGE_SCOPE, CAPACITY_POLICY, COMMODITIES, DRY_VESSELS, FORMULA, FULL_TOLERANCE_SELECTION, GAS_FORMULA, TERMS, VESSEL_CLASSES,
    is_current_gas, supports_full_tolerance_selection, terms_label, valid_case_commodity, vessel_families,
)
from freight_desk.reporting.commercial_brief import commercial_brief
from freight_desk.reporting.formatting import input_message
from freight_desk.sources.baltic_profiles import URL as BALTIC_URL, verify_benchmarks
from freight_desk.sources.fertilizer_reports import market_context
from freight_desk.sources.fearnpulse import fetch_snapshot, latest_saved, save_runtime_snapshot, snapshot_order
from freight_desk.sources.ffa import fetch_braemar, refresh_ifchor
from freight_desk.sources.route_distance import port_catalog
from freight_desk.sources.freightx import latest_report, refresh_report, snapshot_order as hire_order
from freight_desk.sources.shipandbunker import (
    GRADES, PROVIDER, fetch_prices, market_url, read_prices, route_market, save_prices,
)
from freight_desk.validation.numbers import number


ROOT = Path(__file__).resolve().parents[3]
LIMIT = 10_000_000
BUNKER_CACHE_LOCK = Lock()
FEARNPULSE_CACHE_LOCK = Lock()
PORT_FIELDS = {"rate_mt_day", "terms", "time_basis", "draft_limit_m", "port_da_usd", "allowance_days",
               "time_margin_percent", "waiting_days", "calendar"}
PROFILE_FIELDS = {"hire_usd_day", "dwt_mt", "speed_knots", "sea_vlsfo_mt_day", "sea_lsmgo_mt_day",
                  "summer_draft_m", "grain_m3", "tpc_mt_cm", "port_vlsfo_mt_day", "port_lsmgo_mt_day",
                  "bunkers_allowance_mt", "constants_allowance_mt", "tank_m3", "ammonia_cargo_limit_mt"}
FIELDS = {"commodity", "cargo_mt", "stowage_factor_m3_mt", "tolerance_percent", "distance_nm", "start_at",
          "bunker_delay_days", "selling_freight_usd_mt", "hire_usd_day", "other_costs", "fuel.VLSFO.value", "fuel.LSMGO.value"}
FIELDS |= {f"ports.{side}.{key}" for side in ("load", "discharge") for key in PORT_FIELDS}
FIELDS |= {f"profiles.{family}.{key}" for family in VESSEL_CLASSES for key in PROFILE_FIELDS}
GAS_PORT_FIELDS = {"transfer_method", "transfer_value", "transfer_hours_basis", "port_da_usd",
                   "draft_limit_m", "draft_cargo_limit_mt", "waiting_days", "preparation_days", "allowance_days",
                   "compatibility", "compatibility_reference", "compatibility_observed_on",
                   "terminal_reference", "timezone", "calendar", "terms", "time_basis", "time_margin_percent"}
GAS_PROFILE_FIELDS = (PROFILE_FIELDS - {"grain_m3", "tpc_mt_cm", "bunkers_allowance_mt", "constants_allowance_mt"}) | {
    "tank_volume_basis", "usable_tank_fraction", "tank_basis_reference", "documented_limit_basis", "retained_heel_mt",
    "dwcc_mt", "non_cargo_allowance_mt", "weight_condition", "compatibility",
    "compatibility_reference", "compatibility_observed_on", "port_fuel_basis",
    "port_fuel_modes", "hire_source", "hire_observed_on"}
GAS_FIELDS = {"density_mt_m3", "density_condition", "payable_basis",
              "payable_mt", "delivered_mt", "bunker_stage"}
GAS_EDITS = {f"gas.{key}" for key in GAS_FIELDS} | {"gas.laden.speed_knots", "gas.laden.sea_margin_percent"}

# Input precision applies to calculations as well as the form. Unlisted fields retain their original precision.
INPUT_PRECISION = {
    "cargo_mt": 0, "tolerance_percent": 0, "distance_nm": 0,
    "bunker_delay_days": 1, "hire_usd_day": 0,
    "fuel.VLSFO.value": 1, "fuel.LSMGO.value": 1,
}
for _side in ("load", "discharge"):
    for _name, _digits in {"rate_mt_day": 0, "port_da_usd": 0, "time_margin_percent": 0,
                            "waiting_days": 1, "allowance_days": 1}.items():
        INPUT_PRECISION[f"ports.{_side}.{_name}"] = _digits
for _family in VESSEL_CLASSES:
    for _name, _digits in {"hire_usd_day": 0, "dwt_mt": 0, "grain_m3": 0,
                            "speed_knots": 1, "constants_allowance_mt": 1}.items():
        INPUT_PRECISION[f"profiles.{_family}.{_name}"] = _digits


def normalize_amount(value, digits):
    if value in (None, ""):
        return value
    try:
        amount = Decimal(str(value))
        if amount.is_finite():
            return str(amount.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_FLOOR))
    except (InvalidOperation, ValueError):
        pass  # Existing input validation reports invalid values.
    return value


def normalize_inputs(case, paths=None):
    if is_current_gas(case):
        return case
    for path, digits in INPUT_PRECISION.items():
        if paths is not None and path not in paths:
            continue
        target = case
        keys = path.split(".")
        for key in keys[:-1]:
            target = target.get(key) if isinstance(target, dict) else None
        if isinstance(target, dict) and keys[-1] in target:
            target[keys[-1]] = normalize_amount(target[keys[-1]], digits)
    costs = case.get("other_costs")
    if isinstance(costs, list) and (paths is None or "other_costs" in paths):
        for item in costs:
            if isinstance(item, dict) and "amount" in item:
                item["amount"] = normalize_amount(item["amount"], 1)
    return case


class CaseRequest(BaseModel):
    case: dict
    edits: dict = Field(default_factory=dict)


class MarketRefreshRequest(CaseRequest):
    fill_ammonia_defaults: bool = False
    brief_vessel_class: Literal["Handysize", "Supramax", "Ultramax"] | None = None


class EvaluationRequest(CaseRequest):
    vessel_class: Literal["auto", "Handysize", "Supramax", "Ultramax", "SR", "Handy SR"] | None = None
    use_current_profiles: bool = False
    use_full_tolerance: bool = False


def can_edit(case, path):
    if path == "laycan_on":
        return True
    keys = path.split(".")
    if keys[0] in ("ports", "profiles"):
        if len(keys) != 3 or keys[1] not in case[keys[0]]:
            return False
        if is_current_gas(case):
            fields = GAS_PORT_FIELDS if keys[0] == "ports" else GAS_PROFILE_FIELDS
            return keys[2] in fields
    if is_current_gas(case):
        return path in GAS_EDITS or path in FIELDS - {"stowage_factor_m3_mt", "hire_usd_day"}
    return path in FIELDS


class RouteRequest(CaseRequest):
    load: tuple[str, str]
    discharge: tuple[str, str]


class MatrixRequest(CaseRequest):
    origins: list[tuple[str, str]] = Field(min_length=1, max_length=25)
    destinations: list[tuple[str, str]] = Field(min_length=1, max_length=25)
    family: Literal["Handysize", "Supramax", "Ultramax", "SR", "Handy SR"]
    quantity_basis: Literal["minimum", "nominal", "maximum"] = "nominal"
    port_overrides: list[tuple[str, str, str, dict]] = Field(default_factory=list, max_length=50)


def editable_case(request, root=ROOT, *, catalogs=None):
    case = deepcopy(request.case)
    case.pop("risk_assessment", None)
    for path, value in request.edits.items():
        if path in {"risk_assessment", "commodity"}:
            continue
        if case.get("capacity_policy") == CAPACITY_POLICY and path in (
                "ports.load.draft_capacity_vessel", "ports.discharge.draft_capacity_vessel"):
            continue  # Scope for an accompanying draft limit edit, not a case field.
        if path == "case_name":
            name = case_name(value)
            if name:
                case["case_name"] = name
            else:
                case.pop("case_name", None)
            continue
        elif path == "vessel_choice":
            if value is None:
                case.pop("vessel_choice", None)
            elif isinstance(value, str) and value in case["profiles"]:
                case["vessel_choice"] = value
            else:
                raise ValueError("UNSUPPORTED_COMMODITY_OR_CLASS")
            continue
        elif not can_edit(case, path):
            raise ValueError(f"Input tidak dikenal: {path}.")
        elif path.endswith(".terms"):
            select_terms(case, path.split(".")[1], value)
        else:
            if path == "start_at" and isinstance(value, str) and len(value) == 16:
                value += ":00+00:00"
            if path.endswith(".calendar") and isinstance(value, dict):
                holidays = value.get("holidays", [])
                if not isinstance(holidays, list) or not all(isinstance(day, str) for day in holidays):
                    raise ValueError("Tanggal libur kalender tidak valid.")
                value = {**value, "holidays": [day.strip() for day in holidays if day.strip()]}
            if is_current_gas(case) and path.startswith("ports.") and path.endswith(".draft_limit_m"):
                side = path.split(".")[1]
                draft = case["ports"][side].get("draft_limit_m")
                cargo_path = f"ports.{side}.draft_cargo_limit_mt"
                changed = (number(draft, path) if draft is not None else None) != (
                    number(value, path) if value is not None else None)
                if changed and cargo_path not in request.edits:
                    override(case, cargo_path, None)
            override(case, path, value, force=path.endswith(".hire_usd_day"))
    if "commodity" in request.edits:
        set_commodity(case, request.edits["commodity"], root, catalogs=catalogs)
    if "laycan_on" in request.edits:
        laycan_date(case)
        case.setdefault("ffa_market", {"valuation_on": datetime.now(ZoneInfo("Asia/Jakarta")).date().isoformat()})
    if is_current_gas(case):
        for family, profile in case["profiles"].items():
            path = f"profiles.{family}.hire_usd_day"
            source_path = f"profiles.{family}.hire_source"
            date_path = f"profiles.{family}.hire_observed_on"
            if any(name in request.edits for name in (path, source_path, date_path)):
                if path in request.edits and request.case.get("sources", {}).get(path, {}).get("status") == "gas_market_proxy":
                    if source_path not in request.edits:
                        profile["hire_source"] = None
                    if date_path not in request.edits:
                        profile["hire_observed_on"] = None
                reference = case["sources"].setdefault(path, {})
                for key in ("monthly_usd", "days_per_month", "provider", "series"):
                    reference.pop(key, None)
                reference.update(status="manual_override", source=profile.get("hire_source"),
                                 observed_on=profile.get("hire_observed_on"), unit="USD/day", segment="gas_carrier")
    normalize_inputs(case, request.edits)
    if case.get("capacity_policy") == CAPACITY_POLICY:
        edited_limits = [side for side in ("load", "discharge")
                         if f"ports.{side}.draft_cargo_limit_mt" in request.edits]
        for side in edited_limits:
            case["ports"][side].pop("draft_capacity_scope", None)
        clear_stale_draft_limits(case, edited_limits)
        pending = [side for side in edited_limits if case["ports"][side].get("draft_cargo_limit_mt") is not None]
        if pending:
            fallback = getattr(request, "vessel_class", None) or case.get("vessel_choice")
            for side in pending:
                choice = request.edits.get(f"ports.{side}.draft_capacity_vessel")
                if choice is None:
                    if fallback not in case["profiles"]:
                        scenarios = quantities(case.get("cargo_mt"), case.get("tolerance_percent"))
                        fallback = screen_vessel(case, scenarios)["vessel_class"]
                    choice = fallback
                if not isinstance(choice, str) or choice not in case["profiles"]:
                    raise ValueError("UNSUPPORTED_COMMODITY_OR_CLASS")
                case["ports"][side]["draft_capacity_scope"] = draft_capacity_scope(case, choice, side)
    return case


def fearnpulse_snapshot(root):
    runtime = root / "runtime/fearnpulse"
    try:
        snapshot = fetch_snapshot()
        with FEARNPULSE_CACHE_LOCK:
            cached = latest_saved(root, runtime)
            if cached and snapshot_order(cached) > snapshot_order(snapshot):
                return cached, snapshot_order(cached)[0] > snapshot_order(snapshot)[0]
            try:
                save_runtime_snapshot(snapshot, runtime)
            except OSError:
                pass
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return latest_saved(root, runtime), True
    return snapshot, False


def bunker_snapshot(root, market, *, allow_network=True):
    if market is None:
        return {}
    cache = root / "runtime/shipandbunker" / f"{market_url(market).rsplit('/', 1)[-1]}.json"
    try:
        snapshot = fetch_prices(market) if allow_network else None
    except (OSError, ValueError):
        snapshot = None
    if snapshot is None:
        saved = root / "data/market_snapshots/shipandbunker" / cache.name
        cached = read_prices(cache, market) or read_prices(saved, market)
        if cached:
            return {**cached, "market": market, "snapshot_status": "cached"}
        return {"market": market, "provider": PROVIDER, "url": market_url(market)}
    with BUNKER_CACHE_LOCK:
        cached = read_prices(cache, market)
        if cached and cached["observed_on"] > snapshot["observed_on"]:
            return {**cached, "market": market, "snapshot_status": "cached"}
        if cached and cached["fetched_at"] > snapshot["fetched_at"]:
            return {**cached, "market": market, "snapshot_status": "fetched"}
        try:
            save_prices(cache, snapshot)
        except OSError:
            pass
    return {**snapshot, "market": market, "snapshot_status": "fetched"}


def update_bunker_for_route(case, lookup, *, preserve_previous=False):
    if not preserve_previous and all(case["sources"].get(f"fuel.{grade}.value", {}).get("status") == "manual_override"
                                     for grade in GRADES):
        return
    market, basis = route_market(case["ports"]["load"], case["ports"]["discharge"])
    snapshot = {**lookup(market), "basis": basis}
    previous = {}
    if preserve_previous:
        previous = {grade: (item, case["sources"].get(f"fuel.{grade}.value"))
                    for grade, item in case["fuel"].items()
                    if item.get("market") == market and item.get("value") is not None
                    and case["sources"].get(f"fuel.{grade}.value", {}).get("status") != "manual_override"
                    and (snapshot.get("prices", {}).get(grade) is None
                         or (item.get("source_observed_on") or "") > (snapshot.get("observed_on") or ""))}
    sync_bunker(case, snapshot)
    for grade, (item, source) in previous.items():
        case["fuel"][grade] = {**item, "snapshot_status": "cached"}
        if source is not None:
            case["sources"][f"fuel.{grade}.value"] = source


def baltic_status():
    try:
        return verify_benchmarks()
    except (OSError, ValueError) as error:
        return {"url": BALTIC_URL, "checked_at": datetime.now(timezone.utc).isoformat(),
                "status": "changed" if str(error).startswith("BALTIC_BENCHMARK_CHANGED") else "unavailable"}


def applied_market_prices(case):
    def hire(family, profile):
        forward = forward_hire(case, family) or {}
        if forward.get("status") == "applied":
            return forward["selected"]["usd_day"]
        if forward.get("status") in ("outside_horizon", "missing"):
            return None
        return profile.get("hire_usd_day")
    return (
        tuple(case["fuel"][grade].get("value") for grade in GRADES),
        tuple(hire(family, profile) for family, profile in case["profiles"].items()),
    )


def sync_forward_market(case, snapshots, checked_at):
    previous = case.get("ffa_market") or {}
    market = {"valuation_on": checked_at.astimezone(ZoneInfo("Asia/Jakarta")).date().isoformat(),
              "checked_at": checked_at.isoformat(), "horizon_months": FORWARD_HORIZON_MONTHS}
    statuses = {}
    for key, current in snapshots.items():
        saved = previous.get(key)
        if saved and (not current or (saved.get("observed_on") or "") > (current.get("observed_on") or "")):
            market[key] = {**saved, "cached": True}
        elif current:
            market[key] = {**current, "cached": (bool(current.get("cached")) or
                           datetime.fromisoformat(current["fetched_at"]) < checked_at)}
        statuses[key] = "unavailable" if key not in market else "cached" if market[key]["cached"] else "fetched"
    market["source_status"] = statuses
    case["ffa_market"] = market


def refresh_case_market(case, root, *, verify_vessel_catalog=True):
    checked_at = datetime.now(timezone.utc)
    with ThreadPoolExecutor(max_workers=5) as pool:
        market = pool.submit(fearnpulse_snapshot, root)
        dry = case["commodity"] != AMMONIA
        baltic = pool.submit(baltic_status) if dry and verify_vessel_catalog else None
        hire = pool.submit(refresh_report, root) if dry else None
        ffa = pool.submit(refresh_ifchor, root, checked_at) if dry else None
        braemar = pool.submit(fetch_braemar, checked_at) if dry else None
        update_bunker_for_route(case, lambda hub: bunker_snapshot(root, hub), preserve_previous=True)
        snapshot, fallback = market.result()
        previous = case.get("market_snapshot", {})
        if snapshot and snapshot_order(snapshot) >= snapshot_order(previous):
            sync_fearnpulse(case, snapshot, include_legacy_bunkers=False)
        elif snapshot and snapshot_order(snapshot)[0] < snapshot_order(previous)[0]:
            fallback = True
        if dry:
            spot_hire = hire.result()
            saved = case.get("hire_snapshot")
            if spot_hire and hire_order(spot_hire) >= hire_order(saved):
                apply_hire_benchmark(case, spot_hire, preserve_replay=True)
            sync_forward_market(case, {"freightx": (spot_hire or {}).get("ffa_curve"), "ifchor": ffa.result(),
                                       "braemar": braemar.result()}, checked_at)
            if baltic is not None:
                case["profile_source"]["live_verification"] = baltic.result()
        else:
            apply_gas_hire_estimates(case, root)
    return normalize_inputs(case), fallback


def create_app(root=ROOT, *, database_url=None, catalog_password=None):
    catalogs = PostgresCatalog(database_url) if database_url else None
    app = FastAPI(title="Freight Desk", openapi_url=None if catalogs else "/openapi.json")
    api = APIRouter(prefix="/api/v1")
    access, require_catalog = catalog_access(catalog_password if catalogs else None)
    app.include_router(access)

    def read_ports():
        snapshot = catalogs.routing_snapshot() if catalogs is not None else None
        return port_catalog(root, snapshot=snapshot), snapshot

    @app.exception_handler(CatalogUnavailable)
    def catalog_unavailable(_request, _error):
        return JSONResponse(status_code=503, content={"detail": "Katalog internal tidak tersedia."},
                            headers={"Cache-Control": "no-store"})

    if catalogs is not None:
        @app.middleware("http")
        async def prevent_cache(request: Request, call_next):
            response = await call_next(request)
            if request.url.path.startswith("/api/v1/"):
                response.headers["Cache-Control"] = "no-store"
            return response

    @app.exception_handler(ValueError)
    @app.exception_handler(KeyError)
    @app.exception_handler(TypeError)
    def invalid_input(_request, error):
        detail = input_message(error) if isinstance(error, ValueError) else "Periksa nilai dan format input."
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.get("/api/v1/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/v1/readiness")
    def readiness():
        if catalogs is not None:
            catalogs.check_ready()
        return {"status": "ok", "catalog": "postgresql" if catalogs else "files"}

    @api.get("/catalog/{dataset}", dependencies=[Depends(require_catalog)])
    def search_catalog(dataset: Dataset, q: str = Query(default="", max_length=120),
                       limit: int = Query(default=25, ge=1, le=50), offset: int = Query(default=0, ge=0)):
        if catalogs is None:
            raise HTTPException(404)
        return serializable(catalogs.search(dataset, q.strip(), limit, offset))

    @api.get("/catalog")
    def catalog(response: Response):
        response.headers["Cache-Control"] = "no-store"
        choices = catalogs.estimator_choices() if catalogs is not None else {
            "ports": port_catalog(root), "commodities": COMMODITIES,
            "commodity_kinds": {code: "liquid_bulk" if code == AMMONIA else "dry_bulk" for code in COMMODITIES},
            "reference_choices": {"ports": []},
        }
        return {**choices,
                "vessel_options": {commodity: vessel_families({"commodity": commodity,
                                   "formula_version": GAS_FORMULA if commodity == AMMONIA else FORMULA})
                                   for commodity in choices["commodities"]},
                "terms": {code: {"label": terms_label(code)} for code in TERMS},
                "work_windows": {code: {str(i): working_windows(code, i) for i in range(7)} for code in TERMS}}

    @api.get("/cases/default")
    def new_case(response: Response):
        response.headers["Cache-Control"] = "no-store"
        empty_snapshot = {"tc_rates": {}, "bunkers": {}, "fetched_at": None}
        case = default_case(root, empty_snapshot, {}, catalogs=catalogs)
        case, fallback = refresh_case_market(case, root, verify_vessel_catalog=catalogs is None)
        return {"case": serializable(case), "market_fallback": fallback}

    @api.post("/cases/refresh-market")
    def refresh_market(payload: MarketRefreshRequest, response: Response):
        response.headers["Cache-Control"] = "no-store"
        case = editable_case(payload, root, catalogs=catalogs)
        prices = applied_market_prices(normalize_inputs(deepcopy(case)))
        if payload.fill_ammonia_defaults:
            fill_ammonia_planning_defaults(case, root, catalogs=catalogs)
        case, fallback = refresh_case_market(case, root, verify_vessel_catalog=catalogs is None)
        prices_changed = prices != applied_market_prices(case)
        forward = {family: forward_hire(case, family) for family in case["profiles"]}
        family = payload.brief_vessel_class
        if not prices_changed and family in forward and forward[family]:
            nominal = calculate(case, vessel_class=family)["classes"][family]["nominal"]
            forward[family] = forward_freight_curve(case, family, nominal)
        return {"case": serializable(case), "market_fallback": fallback,
                "prices_changed": prices_changed, "forward": serializable(forward),
                "market": serializable(market_context(case))}

    @api.post("/cases/commodity")
    def change_commodity(payload: CaseRequest):
        case = editable_case(payload, root, catalogs=catalogs)
        if case["commodity"] != AMMONIA:
            apply_hire_benchmark(case, latest_report(root))
        return {"case": serializable(case)}

    @api.post("/cases/upgrade-ammonia")
    def upgrade_ammonia(payload: CaseRequest):
        case = editable_case(payload, root, catalogs=catalogs)
        return {"case": serializable(fork_current_gas(case, root, catalogs=catalogs))}

    @api.post("/cases/route")
    def change_route(payload: RouteRequest):
        case = editable_case(payload, root, catalogs=catalogs)
        ports, snapshot = read_ports()
        changed = False
        for side, chosen in (("load", payload.load), ("discharge", payload.discharge)):
            if chosen not in ports:
                raise ValueError("Pelabuhan tidak ditemukan dalam katalog.")
            changed = change_case_port(case, side, chosen, root=root, catalogs=catalogs) or changed
        if changed:
            case.pop("vessel_choice", None)
            update_route(case, root, snapshot=snapshot)
            if case["commodity"] != AMMONIA:
                snapshot = latest_report(root)
                saved = case.get("hire_snapshot")
                if hire_order(saved) > hire_order(snapshot):
                    snapshot = saved
                apply_hire_benchmark(case, snapshot)
            update_bunker_for_route(case, lambda market: bunker_snapshot(root, market))
            normalize_inputs(case)
        return {"case": serializable(case)}

    @api.post("/evaluate")
    def run(payload: EvaluationRequest):
        case = editable_case(payload, root, catalogs=catalogs)
        family = payload.vessel_class or case.get("vessel_choice") or "auto"
        fork = (case["formula_version"] != FORMULA and valid_case_commodity(case)
                and case["commodity"] != AMMONIA and family in DRY_VESSELS
                and (payload.use_current_profiles or family == "Ultramax"))
        if fork:
            case = normalize_inputs(fork_with_current_dry_profiles(case, root, catalogs=catalogs))
        if (case["commodity"] == AMMONIA and
                (not is_current_gas(case) or case["gas"].get("voyage_scope") != AMMONIA_VOYAGE_SCOPE)):
            case = fork_current_gas(case, root, fill_defaults=False, catalogs=catalogs)
            fork = True
        if is_current_gas(case):
            gas_density(case)
        if payload.use_full_tolerance and supports_full_tolerance_selection(case):
            case["vessel_selection_policy"] = FULL_TOLERANCE_SELECTION
        if family != "auto" and family not in vessel_families(case):
            raise ValueError("UNSUPPORTED_COMMODITY_OR_CLASS")
        eligible_vessels = None
        if (case.get("vessel_selection_policy") == FULL_TOLERANCE_SELECTION
                and supports_full_tolerance_selection(case)):
            scenarios = quantities(case.get("cargo_mt"), case.get("tolerance_percent"))
            candidates = screen_vessel(case, scenarios)["candidates"]
            eligible_vessels = [name for name, cap in candidates.items() if cap["fits_maximum"]]
            if not eligible_vessels or (family != "auto" and family not in eligible_vessels):
                checked = candidates.values() if family == "auto" else [candidates[family]]
                if any(cap.get("maximum_status") == "INPUT_ERROR" for cap in checked):
                    raise ValueError("OFFER_CAPACITY_INPUT_REQUIRED")
                if all(cap.get("maximum_status") == "COMPATIBILITY_FAIL" for cap in checked):
                    raise ValueError("OFFER_COMPATIBILITY_FAIL")
                raise ValueError("OFFER_CAPACITY_FAIL")
        if not is_current_gas(case) and any(not case["fuel"][grade].get("value") for grade in GRADES):
            raise ValueError("Isi harga VLSFO dan LSMGO sebelum menghitung freight.")
        result = evaluate(case, vessel_class=family)
        if eligible_vessels is not None:
            result["eligible_vessels"] = eligible_vessels
        market = market_context(result["case"])
        family = result.get("vessel_class") or next(iter(result["classes"]))
        forward = forward_freight_curve(result["case"], family, result["classes"][family]["nominal"])
        return {"case": serializable(result["case"]), "result": serializable(result),
                "forward": serializable(forward),
                "brief": commercial_brief(result, market), "market": serializable(market),
                "package_format": result["case"]["schema"],
                "forked": fork}

    @api.post("/cases/vessel-screen")
    def vessel_screen(payload: EvaluationRequest):
        case = editable_case(payload, root, catalogs=catalogs)
        if payload.use_full_tolerance and supports_full_tolerance_selection(case):
            case["vessel_selection_policy"] = FULL_TOLERANCE_SELECTION
        try:
            scenarios = quantities(case.get("cargo_mt"), case.get("tolerance_percent", "0"))
            stowage_factor = (Decimal(1) if case.get("commodity") == AMMONIA
                              else number(case.get("stowage_factor_m3_mt"), "stowage factor"))
        except ValueError:
            return None
        if stowage_factor <= 0:
            return None
        screened = screen_vessel(case, scenarios, payload.vessel_class or "auto")
        screened["forward"] = forward_hire(case, screened["vessel_class"])
        return serializable(screened)

    @api.post("/matrix")
    def spread(payload: MatrixRequest):
        ports, snapshot = read_ports()
        if any(port not in ports for port in payload.origins + payload.destinations):
            raise ValueError("Pelabuhan matrix tidak ditemukan dalam katalog.")
        case = editable_case(payload, root, catalogs=catalogs)
        overrides = {(side, name, country): values for side, name, country, values in payload.port_overrides}
        @lru_cache
        def lookup(market):
            automatic = [case["fuel"][grade] for grade in GRADES
                         if case["sources"].get(f"fuel.{grade}.value", {}).get("status") != "manual_override"]
            if market and automatic and all(item.get("market") == market and item.get("value") for item in automatic):
                item = automatic[0]
                return {"market": market, "provider": item["provider"], "url": item["source_reference"],
                        "fetched_at": item["fetched_at"], "observed_on": item["source_observed_on"],
                        "snapshot_status": item["snapshot_status"],
                        "prices": {grade: case["fuel"][grade]["value"] for grade in GRADES}}
            return bunker_snapshot(root, market)

        def refresh_bunker(derived):
            update_bunker_for_route(derived, lookup)
            normalize_inputs(derived)

        cells = matrix(case, payload.origins, payload.destinations, payload.family, root, payload.quantity_basis, overrides,
                       refresh_bunker=refresh_bunker, route_snapshot=snapshot)
        for cell in cells:
            cell.pop("result", None)
            reason = cell.get("error") or cell.get("scenario", {}).get("error")
            if reason:
                cell["error"] = input_message(reason)
        return serializable(cells)

    @api.post("/cases/import")
    async def open_case(request: Request):
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > LIMIT:
                raise HTTPException(413, "Paket kasus terlalu besar.")
        return {"case": serializable(import_case(raw))}

    @api.post("/cases/export")
    def save_case(payload: CaseRequest):
        case = import_case(export_case(editable_case(payload, root, catalogs=catalogs)))
        return Response(export_case(case), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="freight-case.json"'})

    app.include_router(api)
    build = root / "frontend/dist"
    if (build / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=build / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        @app.get("/{case_id}", include_in_schema=False)
        @app.get("/katalog", include_in_schema=False)
        def index(case_id: str = ""):
            if case_id and not fullmatch(r"fd_[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", case_id):
                raise HTTPException(404)
            return FileResponse(build / "index.html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app(
    database_url=environ.get("FREIGHT_DESK_DATABASE_URL"),
    catalog_password=environ.get("FREIGHT_DESK_CATALOG_PASSWORD"),
)
