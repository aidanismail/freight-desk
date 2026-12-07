"""FD.5 commercial planning for liquefied anhydrous ammonia."""
from datetime import date, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pilog_cfr_dss.calculations.capacity import (
    capacity_result, evidence_matches, optional_amount, optional_record, weight_and_draft_constraints,
)
from pilog_cfr_dss.calculations.port_time import DAY, advance, calendar_duration, seconds
from pilog_cfr_dss.calculations.voyage_days import sea_days
from pilog_cfr_dss.models.freight_desk import GRADES, TERMS
from pilog_cfr_dss.validation.numbers import number, timestamp

ZERO = Decimal(0)
TRANSFER_METHODS = ("mt_day", "mt_hour", "m3_hour", "fixed_days")
COMPATIBILITY = ("unverified", "verified", "incompatible")


def positive(value, key):
    result = number(value, key)
    if result <= 0:
        raise ValueError("INVALID_RANGE:" + key)
    return result


def gas_density(case):
    return positive(case["gas"].get("density_mt_m3"), "density_mt_m3")


def has_date(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def gas_hire(case, family):
    profile = case["profiles"][family]
    hire = positive(profile.get("hire_usd_day"), "Gas TC hire USD/day")
    recorded = case.get("sources", {}).get("profiles." + family + ".hire_usd_day", {})
    if recorded.get("provider") in ("FreightX", "FIS", "KOBC", "Baltic Exchange") and recorded.get("status") != "manual_override":
        raise ValueError("INCOMPATIBLE_GAS_HIRE_BENCHMARK")
    return hire


def compatibility(fields):
    state = fields.get("compatibility", "unverified")
    if state not in COMPATIBILITY:
        raise ValueError("INVALID_AMMONIA_COMPATIBILITY")
    if state == "verified" and (not str(fields.get("compatibility_reference") or "").strip()
                                or not has_date(fields.get("compatibility_observed_on"))):
        return "unverified"
    return state


def tank_capacity_inputs(profile):
    tank = optional_amount(profile, "tank_m3", greater_than_zero=True)
    fill_basis = profile.get("tank_volume_basis")
    if fill_basis not in ("geometric", "usable"):
        raise ValueError("INVALID_TANK_VOLUME_BASIS")
    fill = optional_amount(profile, "usable_tank_fraction", greater_than_zero=True)
    if fill is not None and fill > 1:
        raise ValueError("INVALID_USABLE_TANK_FRACTION")
    gross_tank = tank if fill_basis == "geometric" else None
    usable = tank if fill_basis == "usable" else tank * fill if tank is not None and fill is not None else None
    heel = optional_amount(profile, "retained_heel_mt")
    doc_basis = profile.get("documented_limit_basis")
    if doc_basis not in ("net", "gross_with_heel", "unverified"):
        raise ValueError("INVALID_DOCUMENTED_LIMIT_BASIS")
    doc = optional_amount(profile, "ammonia_cargo_limit_mt")
    return tank, fill_basis, fill, gross_tank, usable, heel, doc_basis, doc


def ammonia_capacity(case, profile, cargo):
    density = gas_density(case)
    required = cargo / density
    tank, fill_basis, fill, gross_tank, usable, heel, doc_basis, doc = tank_capacity_inputs(profile)
    dwt = optional_amount(profile, "dwt_mt", greater_than_zero=True)
    dwcc = optional_amount(profile, "dwcc_mt")
    allowance = optional_amount(profile, "non_cargo_allowance_mt")
    if dwcc is not None and allowance is not None:
        raise ValueError("CHOOSE_DWCC_OR_ALLOWANCE")
    if dwcc is not None and dwt is not None and dwcc > dwt:
        raise ValueError("INVALID_DWCC")
    # The aggregate allowance describes the constrained vessel condition, including heel if applicable.
    weight = dwcc if dwcc is not None else dwt - allowance if dwt is not None and allowance is not None else None
    # Unknown heel leaves a known upper bound; avoid claiming a verified net intake.
    gross_volume_mt = usable * density if usable is not None else None
    volume = gross_volume_mt - (heel or ZERO) if gross_volume_mt is not None else None
    documented = doc - (heel or ZERO) if doc is not None and doc_basis == "gross_with_heel" else doc
    ports = case["ports"]
    for port in ports.values():
        optional_amount(port, "draft_limit_m", greater_than_zero=True)
    constraints = {
        "VOLUME": volume, "WEIGHT": weight, "GROSS_DWT": dwt if weight is None else None,
        "DRAFT_LOAD": optional_amount(ports["load"], "draft_cargo_limit_mt"),
        "DRAFT_DISCHARGE": optional_amount(ports["discharge"], "draft_cargo_limit_mt"),
        "DOCUMENTED_CARGO_LIMIT": documented,
    }
    known = {key: value for key, value in constraints.items() if value is not None}
    binding = min(known, key=known.get) if known else None
    limit = max(ZERO, known[binding]) if binding else None
    checks = [{"code": key, "status": ("UNVERIFIED" if value is None else "FAIL" if cargo > value else "PASS"),
               "limit_mt": max(ZERO, value) if value is not None else None}
              for key, value in constraints.items()]
    approved = {"VESSEL_NH3": compatibility(profile),
                "TERMINAL_LOAD": compatibility(ports["load"]),
                "TERMINAL_DISCHARGE": compatibility(ports["discharge"])}
    checks.extend({"code": key, "status": {"incompatible": "FAIL", "verified": "PASS",
                   "unverified": "UNVERIFIED"}[value], "limit_mt": None} for key, value in approved.items())
    missing = [key for key, value in (("tank_m3", tank), ("usable_tank_fraction", usable)) if value is None]
    unresolved = [key for key in ("WEIGHT", "DRAFT_LOAD", "DRAFT_DISCHARGE") if constraints[key] is None]
    unresolved += [key for key, value in approved.items() if value == "unverified"]
    if heel is None:
        unresolved.append("HEEL")
    if doc is not None and doc_basis == "unverified":
        unresolved.append("DOCUMENTED_LIMIT_BASIS")
    if not profile.get("tank_basis_reference"):
        unresolved.append("TANK_BASIS")
    if weight is not None and not profile.get("weight_condition"):
        unresolved.append("WEIGHT_CONDITION")
    status = ("COMPATIBILITY_FAIL" if "incompatible" in approved.values() else
              "CAPACITY_FAIL" if limit is not None and cargo > limit else
              "INPUT_ERROR" if missing else "PROVISIONAL" if unresolved else "CALCULATED")
    nominal_util = 100 * required / gross_tank if gross_tank is not None else None
    usable_util = 100 * required / usable if usable is not None else None
    return {
        "status": status, "feasible": status in ("PROVISIONAL", "CALCULATED"),
        "limit_mt": limit, "capacity_limit_mt": limit, "binding": binding, "binding_constraint": binding,
        "cargo_headroom_mt": max(ZERO, limit - cargo) if limit is not None else None,
        "excess_mt": max(ZERO, cargo - limit) if limit is not None else None,
        "volume_required_m3": required, "tank_gross_m3": gross_tank, "usable_volume_m3": usable,
        "density_mt_m3": density, "usable_tank_fraction": fill if fill_basis == "geometric" else None,
        "fill_basis": fill_basis, "gross_tank_utilisation_pct": nominal_util,
        "usable_limit_utilisation_pct": usable_util, "hold_utilisation_percent": usable_util,
        "constraints": constraints, "checks": checks, "missing_inputs": missing,
        "unverified_checks": unresolved, "compatibility": approved, "retained_heel_mt": heel,
        "tank_basis_reference": profile.get("tank_basis_reference"),
        "documented_limit_basis": doc_basis, "draft_method": "documented_cargo_capacity",
    }


def refined_ammonia_capacity(case, family, profile, cargo):
    density = gas_density(case)
    required = cargo / density
    _, fill_basis, fill, gross_tank, usable, heel, doc_basis, doc = tank_capacity_inputs(profile)
    evidence = optional_record(profile, "capacity_evidence")
    loading = optional_record(evidence, "tank_loading")
    approved_loading = (usable is not None and
                        evidence_matches(loading, "approved_matching_condition", "nh3_loading") and
                        optional_amount(loading, "density_mt_m3") == density and
                        optional_amount(loading, "tank_m3") == (gross_tank if fill_basis == "geometric" else usable) and
                        loading.get("tank_volume_basis") == fill_basis and
                        (fill_basis == "usable" or optional_amount(loading, "usable_tank_fraction") == fill))
    heel_data = optional_record(evidence, "heel_density")
    heel_density = optional_amount(heel_data, "density_mt_m3", greater_than_zero=True)
    same_density = heel_density is None or heel_density == density
    heel_volume = ZERO if heel == ZERO else heel / density if heel is not None and same_density else None
    occupied = required + heel_volume if heel_volume is not None else None
    volume_mt = usable * density - (heel if heel_volume is not None else ZERO) if usable is not None else None
    documented = doc - (heel or ZERO) if doc is not None and doc_basis == "gross_with_heel" else doc
    doc_data = optional_record(evidence, "documented_cargo")
    documented_verified = (documented is not None and doc_basis != "unverified" and
                           evidence_matches(doc_data, "owner_confirmed", "nh3_loading") and
                           optional_amount(doc_data, "limit_mt") == doc and doc_data.get("basis") == doc_basis and
                           (doc_basis == "net" or heel is not None))

    weights, statuses, unresolved, methods = weight_and_draft_constraints(case, profile, family, gas=True)
    approved = {"VESSEL_NH3": compatibility(profile),
                "TERMINAL_LOAD": compatibility(case["ports"]["load"]),
                "TERMINAL_DISCHARGE": compatibility(case["ports"]["discharge"])}
    unresolved += [key for key, value in approved.items() if value == "unverified"]
    if heel is None:
        unresolved.append("HEEL")
    elif heel and (not same_density or not evidence_matches(heel_data, "owner_confirmed", "nh3_loading")
                   or heel_density is None):
        unresolved.append("HEEL_DENSITY")
    if not approved_loading:
        unresolved.append("TANK_BASIS" if usable is not None else "TANK_CAPACITY")
    if documented is not None and not documented_verified:
        unresolved.append("DOCUMENTED_LIMIT_BASIS")
    bounds = {"VOLUME": volume_mt, **weights, "DOCUMENTED_CARGO_LIMIT": documented}
    statuses["VOLUME"] = ("NOT_MODELLED" if usable is None else
                          "PASS" if approved_loading and heel_volume is not None and "HEEL_DENSITY" not in unresolved
                          else "INDICATIVE_PASS")
    if documented is not None:
        statuses["DOCUMENTED_CARGO_LIMIT"] = "PASS" if documented_verified else "INDICATIVE_PASS"
    result = capacity_result(cargo, required, bounds, statuses, unresolved,
                             essential_missing=("tank_m3_or_documented_limit",) if usable is None and doc is None else (),
                             incompatible="incompatible" in approved.values())
    result["checks"].extend({"code": key, "status": {"incompatible": "FAIL", "verified": "PASS",
                             "unverified": "UNVERIFIED"}[value], "limit_mt": None} for key, value in approved.items())

    def utilization(volume, denominator):
        return 100 * volume / denominator if volume is not None and denominator is not None else None

    new_gross = utilization(required, gross_tank)
    new_usable = utilization(required, usable)
    loading_status = "approved_matching_condition" if approved_loading else "planning_estimate" if usable is not None else "unknown"
    return {**result, "new_cargo_volume_m3": required, "heel_volume_m3": heel_volume,
            "total_occupied_volume_m3": occupied, "tank_gross_m3": gross_tank, "usable_volume_m3": usable,
            "density_mt_m3": density, "usable_tank_fraction": fill if fill_basis == "geometric" else None,
            "fill_basis": fill_basis, "tank_loading_basis_status": loading_status,
            "gross_tank_utilisation_pct": new_gross, "usable_limit_utilisation_pct": new_usable,
            "hold_utilisation_percent": new_usable, "new_cargo_usable_utilisation_pct": new_usable,
            "total_usable_utilisation_pct": utilization(occupied, usable),
            "total_gross_utilisation_pct": utilization(occupied, gross_tank),
            "compatibility": approved, "retained_heel_mt": heel, "draft_methods": methods,
            "tank_basis_reference": profile.get("tank_basis_reference"), "documented_limit_basis": doc_basis}


def transfer_days(port, quantity, density, start, *, segments=None):
    method = port.get("transfer_method") or "mt_day"
    if method not in TRANSFER_METHODS:
        raise ValueError("GAS_TRANSFER_REQUIRED")
    value = positive(port.get("transfer_value"), "transfer_value")
    if method == "fixed_days":
        if port.get("transfer_hours_basis") == "working":
            raise ValueError("FIXED_GAS_TRANSFER_USES_ELAPSED_TIME")
        return value, value
    divisor = {"mt_day": Decimal(1), "mt_hour": Decimal(24), "m3_hour": density * 24}[method]
    work = quantity / (value * divisor)
    mode = port.get("time_basis")
    basis = port.get("transfer_hours_basis")
    term = port.get("terms", "SHINC")
    if term not in TERMS:
        raise ValueError("UNKNOWN_TERMS")
    if mode == "calendar" or (mode is None and basis == "working"):
        elapsed, _ = calendar_duration(work, start, port.get("calendar", {}),
                                       default_term=term if mode == "calendar" else None, segments=segments)
    elif mode == "factor" or (mode is None and basis == "elapsed"):
        elapsed = work * Decimal(TERMS[term]["factor"])
    else:
        raise ValueError("INVALID_TRANSFER_HOURS_BASIS")
    return work, elapsed


def fuel_rates(profile, mode):
    if mode == "laden":
        return tuple(number(profile.get("sea_" + grade.lower() + "_mt_day"), "sea " + grade, ZERO)
                     for grade in GRADES)
    basis = profile.get("port_fuel_basis") or "inclusive"
    if basis == "inclusive":
        return tuple(number(profile.get("port_" + grade.lower() + "_mt_day"), "port " + grade, ZERO)
                     for grade in GRADES)
    if basis != "by_activity":
        raise ValueError("GAS_PORT_FUEL_BASIS_REQUIRED")
    rates = profile.get("port_fuel_modes", {}).get(mode, {})
    return tuple(number(rates.get(grade.lower() + "_mt_day"), mode + " " + grade, ZERO)
                 for grade in GRADES)


def voyage_activities(case, profile, quantity, start, costs):
    """Construct one voyage from loading to discharge."""
    gas = case["gas"]
    activities = []
    dates, times, legs = {}, {}, {}
    elapsed = ZERO
    density = gas_density(case)

    def add(code, name, days, mode, *, da=ZERO, side=None, other=ZERO, source=None):
        nonlocal elapsed
        begin = advance(start, elapsed)
        elapsed += days
        end = advance(start, elapsed)
        record = {"activity_code": code, "name": name, "days": days,
                  "rates": fuel_rates(profile, mode) if days else (ZERO, ZERO),
                  "start_at": begin.isoformat(), "end_at": end.isoformat(),
                  "port_da_usd": da, "other_usd": other}
        if source:
            record["source"] = source
        if side:
            port = case["ports"][side]
            zone_name = port.get("timezone") or port.get("calendar", {}).get("timezone") or "UTC"
            try:
                zone = ZoneInfo(zone_name)
            except ZoneInfoNotFoundError:
                raise ValueError("INVALID_GAS_TERMINAL_TIMEZONE") from None
            record.update(terminal_side=side, start_local=begin.astimezone(zone).isoformat(),
                          end_local=end.astimezone(zone).isoformat(), timezone=zone_name)
        activities.append(record)

    def operate(side, title):
        port = case["ports"][side]
        for key, label in (("waiting_days", "Tunggu"), ("preparation_days", "Persiapan")):
            days = optional_amount(port, key) or ZERO
            if days:
                add(side + "_" + key, f"{label} {title.lower()}", days, "idle", side=side)
        dates[side + "_start"] = advance(start, elapsed).isoformat()
        segments = []
        work, days = transfer_days(port, quantity, density, advance(start, elapsed), segments=segments)
        da = number(port.get("port_da_usd"), side + ".port_da_usd", ZERO)
        if segments:
            for kind, begin, end in segments:
                duration = seconds(end - begin) / DAY
                if kind == "idle":
                    add(side + "_calendar_idle", f"Jeda jadwal {title.lower()}", duration, "idle", side=side)
                else:
                    add(side, title, duration, side, da=da, side=side)
                    da = ZERO
        elif days > work:
            add(side, title, work, side, da=da, side=side)
            add(side + "_terms_idle", f"Jeda laytime {title.lower()}", days - work, "idle", side=side)
        else:
            add(side, title, days, side, da=da, side=side)
        margin = optional_amount(port, "time_margin_percent") or ZERO
        margin_days = days * margin / 100
        if margin_days:
            add(side + "_margin", f"Margin waktu {title.lower()}", margin_days, "idle", side=side)
        allowance = optional_amount(port, "allowance_days") or ZERO
        if allowance:
            add(side + "_allowance", f"Waktu tambahan {title.lower()}", allowance, "idle", side=side)
        dates[side + "_end"] = advance(start, elapsed).isoformat()
        times[side] = {"base_days": work, "terms_days": days, "margin_percent": margin, "margin_days": margin_days,
                       "operation_days": days + margin_days, "allowance_days": allowance,
                       "method": port.get("transfer_method") or "mt_day", "basis": port.get("transfer_hours_basis")}

    def bunker(stage):
        if gas.get("bunker_stage") == stage:
            days = optional_amount(case, "bunker_delay_days") or ZERO
            if days:
                add("bunkering", "Bunkering", days, "bunker")

    extras = {}
    for item, amount in costs:
        days = optional_amount(item, "duration_days") or ZERO
        stage = item.get("stage") if days else "charter_end"
        if days and stage not in ("before_load", "before_laden", "after_laden", "after_discharge"):
            raise ValueError("GAS_ACTIVITY_STAGE_REQUIRED")
        mode = item.get("fuel_mode") or "idle"
        if mode not in ("idle", "laden"):
            raise ValueError("INVALID_GAS_ACTIVITY_FUEL_MODE")
        extras.setdefault(stage, []).append((item, amount, days, mode))

    def other(stage):
        for item, amount, days, mode in extras.get(stage, []):
            add("other:" + item["id"], item.get("label") or "Biaya lain", days, mode,
                other=amount, source=item.get("source"))

    if gas.get("bunker_stage") not in ("before_laden", "after_laden", "after_discharge"):
        raise ValueError("INVALID_BUNKERING_STAGE")
    other("before_load")
    operate("load", "Muat")
    bunker("before_laden")
    other("before_laden")
    route = gas["laden"]
    supplied_speed = route.get("speed_knots")
    speed = positive(profile.get("speed_knots") if supplied_speed is None else supplied_speed, "laden.speed_knots")
    nm = positive(case.get("distance_nm"), "laden.distance_nm")
    margin = number(route["sea_margin_percent"], "laden.sea_margin_percent", ZERO)
    base_days = sea_days(nm, speed)
    days = base_days * (1 + margin / 100)
    legs["laden"] = {"distance_nm": nm, "speed_knots": speed, "sea_margin_percent": margin,
                     "base_days": base_days, "days": days, "distance_basis": "route"}
    add("laden", "Laut bermuatan", days, "laden")
    dates["laden_arrival"] = advance(start, elapsed).isoformat()
    bunker("after_laden")
    other("after_laden")
    operate("discharge", "Bongkar")
    bunker("after_discharge")
    other("after_discharge")
    other("charter_end")
    dates.update(charter_start=start.isoformat(), charter_end=advance(start, elapsed).isoformat())
    return activities, dates, times, legs


def gas_start(case):
    return timestamp(case.get("start_at")).astimezone(timezone.utc)
