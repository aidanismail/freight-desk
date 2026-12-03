"""FastAPI entry point. Serve the Vite build alongside the calculation API."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from functools import lru_cache
from pathlib import Path
from re import fullmatch
from threading import Lock
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from pilog_cfr_dss.application.freight_desk import (
    apply_hire_benchmark, case_name, default_case, evaluate, export_case, fork_with_current_dry_profiles, import_case, matrix,
    override, select_terms, serializable, set_commodity, sync_bunker, sync_fearnpulse, update_route,
)
from pilog_cfr_dss.calculations.freight_desk import screen_nominal_vessel
from pilog_cfr_dss.calculations.port_time import working_windows
from pilog_cfr_dss.models.freight_desk import (
    AMMONIA, COMMODITIES, DRY_VESSELS, FORMULA, SCHEMA, TERMS, VESSEL_CLASSES, terms_label, vessel_families,
)
from pilog_cfr_dss.reporting.commercial_brief import commercial_brief
from pilog_cfr_dss.reporting.formatting import input_message
from pilog_cfr_dss.sources.baltic_profiles import URL as BALTIC_URL, verify_benchmarks
from pilog_cfr_dss.sources.fertilizer_reports import market_context
from pilog_cfr_dss.sources.fearnpulse import fetch_snapshot, latest_saved, save_runtime_snapshot, snapshot_order
from pilog_cfr_dss.sources.route_distance import port_catalog
from pilog_cfr_dss.sources.freightx import latest_report, refresh_report, snapshot_order as hire_order
from pilog_cfr_dss.sources.shipandbunker import (
    GRADES, PROVIDER, fetch_prices, market_url, read_prices, route_market, save_prices,
)
from pilog_cfr_dss.validation.numbers import number


ROOT = Path(__file__).resolve().parents[3]
LIMIT = 10_000_000
BUNKER_CACHE_LOCK = Lock()
FEARNPULSE_CACHE_LOCK = Lock()
PORT_FIELDS = {"rate_mt_day", "terms", "time_basis", "draft_limit_m", "port_da_usd", "allowance_days",
               "time_margin_percent", "waiting_days", "calendar"}
PROFILE_FIELDS = {"hire_usd_day", "dwt_mt", "speed_knots", "sea_vlsfo_mt_day", "sea_lsmgo_mt_day",
                  "summer_draft_m", "grain_m3", "tpc_mt_cm", "port_vlsfo_mt_day", "port_lsmgo_mt_day",
                  "bunkers_allowance_mt", "constants_allowance_mt", "tank_m3", "ammonia_cargo_limit_mt",
                  "ballast_speed_knots", "ballast_vlsfo_mt_day", "ballast_lsmgo_mt_day"}
FIELDS = {"commodity", "cargo_mt", "stowage_factor_m3_mt", "tolerance_percent", "distance_nm", "start_at",
          "bunker_delay_days", "selling_freight_usd_mt", "hire_usd_day", "other_costs", "fuel.VLSFO.value", "fuel.LSMGO.value"}
FIELDS |= {f"ports.{side}.{key}" for side in ("load", "discharge") for key in PORT_FIELDS}
FIELDS |= {f"profiles.{family}.{key}" for family in VESSEL_CLASSES for key in PROFILE_FIELDS}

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
                            "speed_knots": 1, "ballast_speed_knots": 1, "constants_allowance_mt": 1}.items():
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


def normalize_inputs(case):
    for path, digits in INPUT_PRECISION.items():
        target = case
        keys = path.split(".")
        for key in keys[:-1]:
            target = target.get(key) if isinstance(target, dict) else None
        if isinstance(target, dict) and keys[-1] in target:
            target[keys[-1]] = normalize_amount(target[keys[-1]], digits)
    costs = case.get("other_costs")
    if isinstance(costs, list):
        for item in costs:
            if isinstance(item, dict) and "amount" in item:
                item["amount"] = normalize_amount(item["amount"], 1)
    return case


class CaseRequest(BaseModel):
    case: dict
    edits: dict = Field(default_factory=dict)


class EvaluationRequest(CaseRequest):
    vessel_class: Literal["auto", "Handysize", "Supramax", "Ultramax", "SR", "Handy SR"] | None = None
    use_current_profiles: bool = False


class RouteRequest(CaseRequest):
    load: tuple[str, str]
    discharge: tuple[str, str]


class MatrixRequest(CaseRequest):
    origins: list[tuple[str, str]] = Field(min_length=1, max_length=25)
    destinations: list[tuple[str, str]] = Field(min_length=1, max_length=25)
    family: Literal["Handysize", "Supramax", "Ultramax", "SR", "Handy SR"]
    quantity_basis: Literal["minimum", "nominal", "maximum"] = "nominal"
    port_overrides: list[tuple[str, str, str, dict]] = Field(default_factory=list, max_length=50)


def editable_case(request, root=ROOT):
    case = deepcopy(request.case)
    case.pop("risk_assessment", None)
    for path, value in request.edits.items():
        if path in {"risk_assessment", "commodity"}:
            continue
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
        elif path not in FIELDS:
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
            override(case, path, value, force=path.endswith(".hire_usd_day"))
    if "commodity" in request.edits:
        set_commodity(case, request.edits["commodity"], root)
    return normalize_inputs(case)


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
        cached = read_prices(cache, market)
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
    if all(case["sources"].get(f"fuel.{grade}.value", {}).get("status") == "manual_override" for grade in GRADES):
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
    return (
        tuple(case["fuel"][grade].get("value") for grade in GRADES),
        tuple(profile.get("hire_usd_day") for profile in case["profiles"].values()),
    )


def refresh_case_market(case, root):
    with ThreadPoolExecutor(max_workers=3) as pool:
        market = pool.submit(fearnpulse_snapshot, root)
        baltic = pool.submit(baltic_status)
        hire = pool.submit(refresh_report, root)
        update_bunker_for_route(case, lambda hub: bunker_snapshot(root, hub), preserve_previous=True)
        snapshot, fallback = market.result()
        previous = case.get("market_snapshot", {})
        if snapshot and snapshot_order(snapshot) >= snapshot_order(previous):
            sync_fearnpulse(case, snapshot, include_legacy_bunkers=False)
        elif snapshot and snapshot_order(snapshot)[0] < snapshot_order(previous)[0]:
            fallback = True
        spot_hire = hire.result()
        saved = case.get("hire_snapshot")
        if spot_hire and hire_order(spot_hire) >= hire_order(saved):
            apply_hire_benchmark(case, spot_hire, preserve_replay=True)
        if case["commodity"] != AMMONIA:
            case["profile_source"]["live_verification"] = baltic.result()
    return normalize_inputs(case), fallback


def create_app(root=ROOT):
    app = FastAPI(title="PILOG Freight Desk")
    port_list = port_catalog(root)

    @app.exception_handler(ValueError)
    @app.exception_handler(KeyError)
    @app.exception_handler(TypeError)
    def invalid_input(_request, error):
        detail = input_message(error) if isinstance(error, ValueError) else "Periksa nilai dan format input."
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.get("/api/v1/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/v1/catalog")
    def catalog(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"ports": port_list, "commodities": COMMODITIES,
                "vessel_options": {commodity: vessel_families({"commodity": commodity, "formula_version": FORMULA})
                                   for commodity in COMMODITIES},
                "terms": {code: {"label": terms_label(code)} for code in TERMS},
                "work_windows": {code: {str(i): working_windows(code, i) for i in range(7)} for code in TERMS}}

    @app.get("/api/v1/cases/default")
    def new_case(response: Response):
        response.headers["Cache-Control"] = "no-store"
        empty_snapshot = {"tc_rates": {}, "bunkers": {}, "fetched_at": None}
        case, fallback = refresh_case_market(default_case(root, empty_snapshot, {}), root)
        return {"case": serializable(case), "market_fallback": fallback}

    @app.post("/api/v1/cases/refresh-market")
    def refresh_market(payload: CaseRequest, response: Response):
        response.headers["Cache-Control"] = "no-store"
        case = editable_case(payload, root)
        prices = applied_market_prices(case)
        case, fallback = refresh_case_market(case, root)
        return {"case": serializable(case), "market_fallback": fallback,
                "prices_changed": prices != applied_market_prices(case),
                "market": serializable(market_context(case))}

    @app.post("/api/v1/cases/commodity")
    def change_commodity(payload: CaseRequest):
        case = editable_case(payload, root)
        apply_hire_benchmark(case, latest_report(root))
        return {"case": serializable(case)}

    @app.post("/api/v1/cases/route")
    def change_route(payload: RouteRequest):
        case = editable_case(payload, root)
        changed = False
        for side, chosen in (("load", payload.load), ("discharge", payload.discharge)):
            if chosen not in port_list:
                raise ValueError("Pelabuhan tidak ditemukan dalam katalog.")
            current = case["ports"][side]
            if chosen != (current["name"], current["country"]):
                current.update(name=chosen[0], country=chosen[1], draft_limit_m=None)
                case["sources"].pop(f"ports.{side}.draft_limit_m", None)
                changed = True
        if changed:
            case.pop("vessel_choice", None)
            update_route(case, root)
            snapshot = latest_report(root)
            saved = case.get("hire_snapshot")
            if hire_order(saved) > hire_order(snapshot):
                snapshot = saved
            apply_hire_benchmark(case, snapshot)
            update_bunker_for_route(case, lambda market: bunker_snapshot(root, market))
            normalize_inputs(case)
        return {"case": serializable(case)}

    @app.post("/api/v1/evaluate")
    def run(payload: EvaluationRequest):
        case = editable_case(payload, root)
        if any(not case["fuel"][grade].get("value") for grade in GRADES):
            raise ValueError("Isi harga VLSFO dan LSMGO sebelum menghitung freight.")
        family = payload.vessel_class or case.get("vessel_choice") or "auto"
        fork = (case["formula_version"] != FORMULA and case["commodity"] in COMMODITIES
                and case["commodity"] != AMMONIA and family in DRY_VESSELS
                and (payload.use_current_profiles or family == "Ultramax"))
        if fork:
            case = normalize_inputs(fork_with_current_dry_profiles(case, root))
        result = evaluate(case, vessel_class=family)
        market = market_context(result["case"])
        return {"case": serializable(result["case"]), "result": serializable(result),
                "brief": commercial_brief(result, market), "market": serializable(market), "package_format": SCHEMA,
                "forked": fork}

    @app.post("/api/v1/cases/vessel-screen")
    def vessel_screen(payload: EvaluationRequest):
        case = editable_case(payload, root)
        try:
            cargo_mt = number(case.get("cargo_mt"), "muatan nominal")
            stowage_factor = (Decimal(1) if case.get("commodity") == AMMONIA
                              else number(case.get("stowage_factor_m3_mt"), "stowage factor"))
        except ValueError:
            return None
        if cargo_mt <= 0 or stowage_factor <= 0:
            return None
        return serializable(screen_nominal_vessel(case, cargo_mt, payload.vessel_class or "auto"))

    @app.post("/api/v1/matrix")
    def spread(payload: MatrixRequest):
        if any(port not in port_list for port in payload.origins + payload.destinations):
            raise ValueError("Pelabuhan matrix tidak ditemukan dalam katalog.")
        case = editable_case(payload, root)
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
                       refresh_bunker=refresh_bunker)
        for cell in cells:
            cell.pop("result", None)
            reason = cell.get("error") or cell.get("scenario", {}).get("error")
            if reason:
                cell["error"] = input_message(reason)
        return serializable(cells)

    @app.post("/api/v1/cases/import")
    async def open_case(request: Request):
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > LIMIT:
                raise HTTPException(413, "Paket kasus terlalu besar.")
        return {"case": serializable(normalize_inputs(import_case(raw)))}

    @app.post("/api/v1/cases/export")
    def save_case(payload: CaseRequest):
        case = import_case(export_case(editable_case(payload, root)))
        return Response(export_case(case), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="freight-case.json"'})

    build = root / "frontend/dist"
    if (build / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=build / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        @app.get("/{case_id}", include_in_schema=False)
        def index(case_id: str = ""):
            if case_id and not fullmatch(r"fd_[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", case_id):
                raise HTTPException(404)
            return FileResponse(build / "index.html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
