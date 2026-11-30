"""FastAPI entry point. Serve the Vite build alongside the calculation API."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from functools import lru_cache
from os import getenv
from pathlib import Path
from threading import Lock
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from pilog_cfr_dss.application.freight_desk import (
    apply_fis, default_case, evaluate, export_case, import_case, matrix,
    override, select_terms, serializable, sync_bunker, sync_fearnpulse, update_route,
)
from pilog_cfr_dss.calculations.port_time import working_windows
from pilog_cfr_dss.models.freight_desk import COMMODITIES, SCHEMA, TERMS
from pilog_cfr_dss.models.risk import AGREEMENTS, BASES, PARTIES, STATUSES, STRESSES, voyage_scope
from pilog_cfr_dss.reporting.commercial_brief import commercial_brief
from pilog_cfr_dss.sources.baltic_profiles import URL as BALTIC_URL, verify_benchmarks
from pilog_cfr_dss.sources.fertilizer_reports import destination_context
from pilog_cfr_dss.sources.fearnpulse import fetch_snapshot, latest_saved, save_runtime_snapshot
from pilog_cfr_dss.sources.route_distance import port_catalog
from pilog_cfr_dss.sources.fis import latest_report
from pilog_cfr_dss.sources.shipandbunker import (
    GRADES, PROVIDER, fetch_prices, market_url, read_prices, route_market, save_prices,
)


ROOT = Path(__file__).resolve().parents[3]
LIMIT = 10_000_000
BUNKER_CACHE_LOCK = Lock()
PORT_FIELDS = {"rate_mt_day", "terms", "time_basis", "draft_limit_m", "port_da_usd", "allowance_days",
               "time_margin_percent", "waiting_days", "calendar"}
PROFILE_FIELDS = {"hire_usd_day", "dwt_mt", "speed_knots", "sea_vlsfo_mt_day", "sea_lsmgo_mt_day",
                  "summer_draft_m", "grain_m3", "tpc_mt_cm", "port_vlsfo_mt_day", "port_lsmgo_mt_day",
                  "bunkers_allowance_mt", "constants_allowance_mt"}
FIELDS = {"commodity", "cargo_mt", "stowage_factor_m3_mt", "tolerance_percent", "distance_nm", "start_at",
          "bunker_delay_days", "selling_freight_usd_mt", "hire_usd_day", "other_costs", "fuel.VLSFO.value", "fuel.LSMGO.value"}
FIELDS |= {f"ports.{side}.{key}" for side in ("load", "discharge") for key in PORT_FIELDS}
FIELDS |= {f"profiles.{family}.{key}" for family in ("Handysize", "Supramax") for key in PROFILE_FIELDS}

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
for _family in ("Handysize", "Supramax"):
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


class RouteRequest(CaseRequest):
    load: tuple[str, str]
    discharge: tuple[str, str]


class MatrixRequest(CaseRequest):
    origins: list[tuple[str, str]] = Field(min_length=1, max_length=25)
    destinations: list[tuple[str, str]] = Field(min_length=1, max_length=25)
    family: Literal["Handysize", "Supramax"]
    quantity_basis: Literal["minimum", "nominal", "maximum"] = "nominal"
    port_overrides: list[tuple[str, str, str, dict]] = Field(default_factory=list, max_length=50)


def editable_case(request):
    case = deepcopy(request.case)
    risk = request.edits.get("risk_assessment", case.get("risk_assessment"))
    for path, value in request.edits.items():
        if path == "risk_assessment":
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
            override(case, path, value)
    if risk is None:
        case.pop("risk_assessment", None)
    elif isinstance(risk, dict):
        case["risk_assessment"] = {**risk, "scope": voyage_scope(case)} if risk.get("scope") == "confirm" else risk
    else:
        raise ValueError("Status transaksi tidak valid.")
    return normalize_inputs(case)


def fearnpulse_snapshot(root):
    runtime = root / "runtime/fearnpulse"
    try:
        snapshot = fetch_snapshot()
        try:
            save_runtime_snapshot(snapshot, runtime)
        except OSError:
            pass
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return latest_saved(root, runtime), True
    return snapshot, False


def bunker_snapshot(root, market):
    if market is None:
        return {}
    cache = root / "runtime/shipandbunker" / f"{market_url(market).rsplit('/', 1)[-1]}.json"
    try:
        snapshot = fetch_prices(market)
    except (OSError, ValueError):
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


def update_bunker_for_route(case, lookup):
    if all(case["sources"].get(f"fuel.{grade}.value", {}).get("status") == "manual_override" for grade in GRADES):
        return
    market, basis = route_market(case["ports"]["load"], case["ports"]["discharge"])
    sync_bunker(case, {**lookup(market), "basis": basis})


def baltic_status():
    try:
        return verify_benchmarks()
    except (OSError, ValueError) as error:
        return {"url": BALTIC_URL, "checked_at": datetime.now(timezone.utc).isoformat(),
                "status": "changed" if str(error).startswith("BALTIC_BENCHMARK_CHANGED") else "unavailable"}


def create_app(root=ROOT, *, risk_enabled=None):
    if risk_enabled is None:
        risk_enabled = getenv("FREIGHT_RISK_ENABLED") == "1"
    app = FastAPI(title="PILOG Freight Desk")
    port_list = port_catalog(root)

    @app.exception_handler(ValueError)
    @app.exception_handler(KeyError)
    @app.exception_handler(TypeError)
    def invalid_input(_request, error):
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.get("/api/v1/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/v1/catalog")
    def catalog(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"ports": port_list, "commodities": COMMODITIES, "terms": serializable(TERMS),
                "work_windows": {code: {str(i): working_windows(code, i) for i in range(7)} for code in TERMS},
                "risk_enabled": risk_enabled,
                "risk": {"agreements": AGREEMENTS, "statuses": STATUSES, "bases": BASES,
                         "parties": PARTIES, "stresses": STRESSES}}

    @app.get("/api/v1/cases/default")
    def new_case(response: Response):
        response.headers["Cache-Control"] = "no-store"
        with ThreadPoolExecutor(max_workers=3) as pool:
            market = pool.submit(fearnpulse_snapshot, root)
            baltic = pool.submit(baltic_status)
            empty_snapshot = {"tc_rates": {}, "bunkers": {}, "fetched_at": None}
            case = default_case(root, empty_snapshot, {})
            update_bunker_for_route(case, lambda hub: bunker_snapshot(root, hub))
            snapshot, fallback = market.result()
            sync_fearnpulse(case, snapshot or empty_snapshot, include_legacy_bunkers=False)
            case["profile_source"]["live_verification"] = baltic.result()
            normalize_inputs(case)
        return {"case": serializable(case), "market_fallback": fallback}

    @app.post("/api/v1/cases/route")
    def change_route(payload: RouteRequest):
        case = editable_case(payload)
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
            update_route(case, root)
            apply_fis(case, latest_report(root) or case.get("hire_snapshot"))
            update_bunker_for_route(case, lambda market: bunker_snapshot(root, market))
            normalize_inputs(case)
        return {"case": serializable(case)}

    @app.post("/api/v1/evaluate")
    def run(payload: CaseRequest):
        case = editable_case(payload)
        if any(not case["fuel"][grade].get("value") for grade in GRADES):
            raise ValueError("Isi harga VLSFO dan LSMGO sebelum menghitung freight.")
        result = evaluate(case, include_risk=risk_enabled)
        snapshot = case["report_snapshot"]
        destination = case["ports"]["discharge"]["country"]
        market = {"prices": destination_context(snapshot, case["commodity"], destination),
                  "voyages": [item for item in snapshot["records"] if item["kind"] == "freight"
                              and item["product"] in (case["commodity"], "dry_bulk_fertilizer")]}
        return {"case": serializable(result["case"]), "result": serializable(result), "brief": commercial_brief(result),
                "market": serializable(market), "package_format": SCHEMA}

    @app.post("/api/v1/matrix")
    def spread(payload: MatrixRequest):
        if any(port not in port_list for port in payload.origins + payload.destinations):
            raise ValueError("Pelabuhan matrix tidak ditemukan dalam katalog.")
        case = editable_case(payload)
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
        return serializable([{key: value for key, value in cell.items() if key != "result"} for cell in cells])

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
        case = import_case(export_case(editable_case(payload)))
        return Response(export_case(case), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="freight-case.json"'})

    build = root / "frontend/dist"
    if (build / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=build / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(build / "index.html")

    return app


app = create_app()
