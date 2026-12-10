"""Deterministic dry-bulk and ammonia calculator shared by UI, CLI and matrix."""
from decimal import Decimal, ROUND_CEILING, localcontext
import json
from freight_desk.calculations.capacity import bulk_capacity, capacity_result, cargo_limits, refined_bulk_capacity
from freight_desk.calculations.ammonia import (
    ammonia_capacity, gas_density, gas_hire, gas_start, has_date, positive, refined_ammonia_capacity, voyage_activities,
)
from freight_desk.calculations.voyage_days import sea_days
from freight_desk.calculations.costs import daily_cost_usd
from freight_desk.calculations.fuel import fuel_cost_usd, sea_fuel_mt
from freight_desk.calculations.forward_hire import forward_hire, laycan_date
from freight_desk.calculations.port_time import advance, port_duration
from freight_desk.models.freight_desk import (
    AMMONIA, AMMONIA_DENSITY_MT_M3, AMMONIA_VOYAGE_SCOPE, CAPACITY_POLICY, CLASS_HIRE_FORMULAS, COMMODITIES, GAS_FORMULA,
    FULL_TOLERANCE_SELECTION, GAS_FILL_FRACTION, GAS_FORMULAS, GRADES, SUPPORTED_SCHEMAS, is_current_gas,
    supports_full_tolerance_selection, terms_catalog, vessel_families,
)
from freight_desk.validation.numbers import number, timestamp

ZERO = Decimal(0)


def quantities(cargo, tolerance_percent):
    q, t = number(cargo, "cargo_mt"), number(tolerance_percent, "tolerance_percent")
    if q <= 0 or not 0 <= t < 100:
        raise ValueError("INVALID_CARGO_OR_TOLERANCE")
    return {"minimum": q * (1 - t / 100), "nominal": q, "maximum": q * (1 + t / 100)}


def _activity(name, days, hire_rate, vlsfo_rate, lsmgo_rate, prices, port_da=ZERO, extra=ZERO):
    vlsfo = sea_fuel_mt(days, vlsfo_rate)
    lsmgo = sea_fuel_mt(days, lsmgo_rate)
    hire = daily_cost_usd(days, hire_rate)
    fuel = fuel_cost_usd(vlsfo, prices["VLSFO"]) + fuel_cost_usd(lsmgo, prices["LSMGO"])
    return {"activity": name, "days": days, "hire_rate": hire_rate, "hire_usd": hire,
            "vlsfo_mt": vlsfo, "lsmgo_mt": lsmgo, "bunker_usd": fuel,
            "port_da_usd": port_da, "other_usd": extra,
            "total_usd": hire + fuel + port_da + extra}


def ammonia_volume_limit(profile):
    tank = number(profile["tank_m3"], "volume tangki") * Decimal(GAS_FILL_FRACTION)
    if tank <= 0:
        raise ValueError("INVALID_RANGE:volume tangki")
    volume_limit = tank * Decimal(AMMONIA_DENSITY_MT_M3)
    documented = profile.get("ammonia_cargo_limit_mt")
    limit = min(volume_limit, number(documented)) if documented is not None else volume_limit
    return tank, limit


def cargo_capacity(case, profile, quantity, family=None):
    if case.get("capacity_policy") == CAPACITY_POLICY and case.get("commodity") != AMMONIA:
        return refined_bulk_capacity(case, family, profile, quantity, number(case["stowage_factor_m3_mt"], "SF"))
    drafts = [case["ports"][side]["draft_limit_m"] for side in ("load", "discharge")]
    if case.get("commodity") == AMMONIA:
        tank, _ = ammonia_volume_limit(profile)
        density = Decimal(AMMONIA_DENSITY_MT_M3)
        return cargo_limits(profile, quantity, drafts, usable_volume_m3=tank,
                            required_volume_m3=quantity / density, volume_limit_mt=tank * density,
                            certified_limit_mt=profile["ammonia_cargo_limit_mt"])
    return bulk_capacity(profile, quantity, number(case["stowage_factor_m3_mt"], "SF"), drafts)


def screen_nominal_vessel(case, quantity, vessel_class="auto"):
    if case.get("capacity_policy") == CAPACITY_POLICY:
        families = vessel_families(case) if vessel_class == "auto" else (vessel_class,)
        candidates = {family: capacity_screen(case, family, quantity) for family in families}
        first_fit = next((family for family, cap in candidates.items() if cap["feasible"]), None)
        selected = first_fit or gas_diagnostic_candidate(candidates)
        cap = candidates[selected]
        return {"vessel_class": selected, "status": cap["status"], "limit_mt": cap["limit_mt"],
                "smallest_nominal_fit": first_fit, "candidates": candidates}
    if is_current_gas(case):
        families = vessel_families(case) if vessel_class == "auto" else (vessel_class,)
        candidates = {family: gas_screen(case, family, quantity) for family in families}
        fits = [family for family, cap in candidates.items() if cap["feasible"]]
        selected = fits[0] if fits else gas_diagnostic_candidate(candidates)
        cap = candidates[selected]
        return {"vessel_class": selected, "status": cap["status"], "limit_mt": cap.get("limit_mt"),
                "smallest_nominal_fit": fits[0] if fits else None, "candidates": candidates}
    limit = None
    families = vessel_families(case) if vessel_class == "auto" else (vessel_class,)
    for family in families:
        try:
            profile = case["profiles"][family]
            if case.get("commodity") == AMMONIA:
                _, limit = ammonia_volume_limit(profile)
                if quantity > limit:
                    continue
            capacity = cargo_capacity(case, profile, quantity)
        except (ValueError, KeyError, TypeError):
            # Missing inputs on a candidate cannot establish that a larger ship is necessary.
            return {"vessel_class": family, "status": "INPUT_ERROR"}
        limit = capacity["limit_mt"]
        if capacity["feasible"]:
            return {"vessel_class": family, "status": "FITS", "limit_mt": capacity["limit_mt"]}
    return {"vessel_class": family, "status": "CAPACITY_FAIL", "limit_mt": limit}


def gas_diagnostic_candidate(candidates):
    if all(cap["status"] == "CAPACITY_FAIL" for cap in candidates.values()):
        return max(candidates, key=lambda family: candidates[family]["limit_mt"])
    return next(iter(candidates))


def screen_vessel(case, qs, vessel_class="auto"):
    """Screen both ends of the offer before costing a single vessel class."""
    if (case.get("vessel_selection_policy") != FULL_TOLERANCE_SELECTION
            or not supports_full_tolerance_selection(case)):
        return screen_nominal_vessel(case, qs["nominal"], vessel_class)

    def check(family, quantity):
        if case.get("capacity_policy") == CAPACITY_POLICY:
            return capacity_screen(case, family, quantity)
        if is_current_gas(case):
            return gas_screen(case, family, quantity)
        try:
            capacity = cargo_capacity(case, case["profiles"][family], quantity)
        except (ValueError, KeyError, TypeError):
            return {"feasible": False, "status": "INPUT_ERROR", "limit_mt": None}
        return {**capacity, "status": "FITS" if capacity["feasible"] else "CAPACITY_FAIL"}

    with localcontext() as context:
        context.prec = 40
        families = vessel_families(case) if vessel_class == "auto" else (vessel_class,)
        candidates = {}
        for family in families:
            nominal = check(family, qs["nominal"])
            maximum = check(family, qs["maximum"]) if nominal["feasible"] and qs["maximum"] != qs["nominal"] else nominal
            candidates[family] = {**nominal, "maximum_status": maximum["status"], "fits_maximum": maximum["feasible"]}
        nominal_fit = next((family for family, cap in candidates.items() if cap["feasible"]), None)
        full_fit = next((family for family, cap in candidates.items() if cap["fits_maximum"]), None)
        selected = full_fit or nominal_fit or gas_diagnostic_candidate(candidates)
        cap = candidates[selected]
        return {"vessel_class": selected, "status": cap["status"], "limit_mt": cap["limit_mt"],
                "selection_basis": "full_tolerance" if full_fit else "nominal_only" if nominal_fit else "no_fit",
                "smallest_nominal_fit": nominal_fit, "smallest_full_tolerance_fit": full_fit,
                "candidates": candidates}


def _scenario(case, family, profile, quantity, prices):
    load, discharge = case["ports"]["load"], case["ports"]["discharge"]
    if case.get("commodity") == AMMONIA:
        _, limit = ammonia_volume_limit(profile)
        if quantity > limit:
            return {"vessel_class": family, "cargo_mt": quantity, "feasible": False, "ledger": [],
                    "status": "CAPACITY_FAIL", "capacity": {"limit_mt": limit, "excess_mt": quantity - limit}}
    refined = case.get("capacity_policy") == CAPACITY_POLICY
    cap = capacity_screen(case, family, quantity) if refined else cargo_capacity(case, profile, quantity)
    result = {"vessel_class": family, "cargo_mt": quantity, "capacity": cap,
              "feasible": cap["feasible"], "ledger": [],
              "status": cap["status"] if refined else "CAPACITY_FAIL" if not cap["feasible"] else "CALCULATED"}
    if refined and cap["status"] == "INPUT_ERROR":
        result["error"] = cap.get("error") or "OFFER_CAPACITY_INPUT_REQUIRED"
    if refined:
        result.update(requested_cargo_mt=quantity, freight_paying_cargo_mt=None)
    if not cap["feasible"]:
        return result
    forward = forward_hire(case, family)
    if forward and forward["status"] == "missing":
        raise ValueError("FFA_MONTH_UNAVAILABLE")
    if forward and forward["status"] == "outside_horizon":
        raise ValueError("FFA_OUTSIDE_HORIZON")
    if forward and forward["status"] == "applied":
        hire = number(forward["selected"]["usd_day"], "hire_usd_day", ZERO)
        result["forward_hire_quote"] = forward["selected"]
    else:
        hire = number(profile["hire_usd_day"] if case["formula_version"] in CLASS_HIRE_FORMULAS else case["hire_usd_day"],
                      "hire_usd_day", ZERO)
    if case["formula_version"] in CLASS_HIRE_FORMULAS and hire == ZERO:
        raise ValueError("HIRE_MUST_BE_POSITIVE")
    speed = number(profile["speed_knots"], "speed_knots")
    sea = sea_days(number(case["distance_nm"], "distance_nm"), speed)
    cursor = timestamp(case["start_at"])
    port_v = number(profile["port_vlsfo_mt_day"], "port_vlsfo_mt_day", ZERO)
    port_m = number(profile["port_lsmgo_mt_day"], "port_lsmgo_mt_day", ZERO)
    ledger = []
    dates = {}
    port_times = {}
    for side, port in (("load", load), ("discharge", discharge)):
        waiting = number(port["waiting_days"], side + "_waiting_days", ZERO)
        cursor = advance(cursor, waiting)
        dates[side + "_start"] = cursor.isoformat()
        elapsed, end = port_duration(quantity, port, cursor)
        margin = number(port.get("time_margin_percent", "0"), side + "_time_margin_percent", ZERO)
        extra_time = elapsed * margin / Decimal(100)
        port_times[side] = {"base_days": quantity / number(port["rate_mt_day"], side + "_rate_mt_day"),
                            "terms_days": elapsed, "margin_percent": margin,
                            "margin_days": extra_time, "operation_days": elapsed + extra_time}
        end = advance(end, extra_time)
        elapsed += extra_time
        allowance = number(port["allowance_days"], side + "_allowance_days", ZERO)
        cursor = advance(end, allowance)
        dates[side + "_end"] = cursor.isoformat()
        if waiting:
            ledger.append(_activity("Tunggu " + side, waiting, hire, port_v, port_m, prices))
        ledger.append(_activity("Muat" if side == "load" else "Bongkar", elapsed + allowance,
                                hire, port_v, port_m, prices, number(port["port_da_usd"], side + "_DA", ZERO)))
        if side == "load":
            cursor = advance(cursor, sea)
            ledger.append(_activity("Laut bermuatan", sea, hire,
                         number(profile["sea_vlsfo_mt_day"], "sea_vlsfo_mt_day", ZERO),
                         number(profile["sea_lsmgo_mt_day"], "sea_lsmgo_mt_day", ZERO), prices))
    delay = number(case["bunker_delay_days"], "bunker_delay_days", ZERO)
    if delay:
        ledger.append(_activity("Bunker delay", delay, hire, port_v, port_m, prices))
    extra = other_cost(case)
    if extra:
        ledger.append(_activity("Biaya lain", ZERO, hire, ZERO, ZERO, prices, extra=extra))
    return summarize(result, ledger, quantity, case, hire, sea, dates, port_times, extra)


def other_cost_lines(case):
    cost_ids = set()
    for item in case["other_costs"]:
        if not item.get("id") or item["id"] in cost_ids or item.get("unit") != "USD":
            raise ValueError("INVALID_OR_DUPLICATE_OTHER_COST")
        cost_ids.add(item["id"])
        yield item, number(item["amount"], item["id"], ZERO)


def other_cost(case):
    return sum((amount for _, amount in other_cost_lines(case)), ZERO)


def freight_rates(total, payable):
    freight = total / payable
    return freight, freight.quantize(Decimal(".01"), rounding=ROUND_CEILING)


def forward_freight_curve(case, family, nominal):
    """Reprice the nominal voyage ledger using each monthly FFA hire benchmark."""
    forward = forward_hire(case, family)
    if not forward or not nominal.get("feasible"):
        return forward
    with localcontext() as context:
        context.prec = 40
        payable = nominal.get("freight_paying_cargo_mt", nominal["cargo_mt"])

        def reprice(quote):
            hire = number(quote["usd_day"], "hire_usd_day", ZERO)
            hire_cost = sum((daily_cost_usd(activity["days"], hire) for activity in nominal["ledger"]), ZERO)
            _, indication = freight_rates(nominal["voyage_expenses_usd"] + hire_cost, payable)
            return {**quote, "freight_usd_mt": indication}

        points = []
        for point in forward["points"]:
            if point.get("usd_day") is None:
                points.append(point)
                continue
            priced = reprice(point)
            if "range" in point:
                priced["range"] = {side: reprice(quote) for side, quote in point["range"].items()}
            points.append(priced)
    return {**forward, "points": points}


def summarize(result, ledger, payable, case, hire, sailing_days, dates, port_times, extra):
    days = sum((x["days"] for x in ledger), ZERO)
    hire_total = sum((x["hire_usd"] for x in ledger), ZERO)
    expenses = sum((x["bunker_usd"] + x["port_da_usd"] + x["other_usd"] for x in ledger), ZERO)
    total = expenses + hire_total
    freight, minimum = freight_rates(total, payable)
    quoted = case.get("selling_freight_usd_mt")
    commercial = None
    if quoted is not None:
        rate = number(quoted, "selling_freight_usd_mt", ZERO)
        revenue = rate * payable  # commission fixed at 0% by approved policy
        surplus = revenue - total
        commercial = {"selling_freight_usd_mt": rate, "net_freight_revenue_usd": revenue,
                      "surplus_usd": surplus, "tce_usd_day": (revenue - expenses) / days,
                      "rate_change_to_break_even": max(ZERO, minimum - rate),
                      "shortfall_usd": max(ZERO, -surplus)}
    result.update(ledger=ledger, port_times=port_times, days=days, sea_days=sailing_days, hire_rate_usd_day=hire, hire_usd=hire_total,
                  voyage_expenses_usd=expenses, total_usd=total, freight_usd_mt=freight,
                  minimum_offer_usd_mt=minimum, commercial=commercial, timeline=dates,
                  bunker_usd=sum((x["bunker_usd"] for x in ledger), ZERO),
                  port_da_usd=sum((x["port_da_usd"] for x in ledger), ZERO),
                  other_usd=extra)
    if case.get("capacity_policy") == CAPACITY_POLICY:
        result.update(requested_cargo_mt=result["cargo_mt"], freight_paying_cargo_mt=payable)
    return result


def gas_screen(case, family, quantity):
    if case.get("capacity_policy") == CAPACITY_POLICY:
        return capacity_screen(case, family, quantity)
    try:
        return ammonia_capacity(case, case["profiles"][family], quantity)
    except (ValueError, KeyError, TypeError) as error:
        return {"status": "INPUT_ERROR", "feasible": False, "limit_mt": None,
                "capacity_limit_mt": None, "binding": None, "binding_constraint": None,
                "volume_required_m3": None, "usable_volume_m3": None, "tank_gross_m3": None,
                "density_mt_m3": case.get("gas", {}).get("density_mt_m3"), "fill_basis": None,
                "usable_tank_fraction": None, "gross_tank_utilisation_pct": None,
                "usable_limit_utilisation_pct": None, "hold_utilisation_percent": None,
                "cargo_headroom_mt": None, "excess_mt": None, "constraints": {}, "checks": [],
                "missing_inputs": [], "unverified_checks": [], "compatibility": {}, "retained_heel_mt": None,
                "tank_basis_reference": None, "documented_limit_basis": None,
                "draft_method": "documented_cargo_capacity", "error": str(error)}


def capacity_screen(case, family, quantity):
    try:
        profile = case["profiles"][family]
        return (refined_ammonia_capacity(case, family, profile, quantity) if is_current_gas(case) else
                cargo_capacity(case, profile, quantity, family))
    except (ValueError, KeyError, TypeError) as error:
        return {**capacity_result(quantity, None, {}, {}, []), "error": str(error)}


def gas_scenario(case, family, quantity):
    cap = gas_screen(case, family, quantity)
    result = {"vessel_class": family, "cargo_mt": quantity, "capacity": cap, "ledger": [],
              "feasible": False, "status": cap["status"], "commercial": None,
              "freight_usd_mt": None, "minimum_offer_usd_mt": None}
    if case.get("capacity_policy") == CAPACITY_POLICY:
        result.update(requested_cargo_mt=quantity, freight_paying_cargo_mt=None)
    if not cap["feasible"]:
        if cap["status"] == "INPUT_ERROR":
            result["error"] = cap.get("error") or "GAS_CAPACITY_INPUT_REQUIRED:" + ", ".join(cap["missing_inputs"])
        return result
    profile = case["profiles"][family]
    try:
        hire = gas_hire(case, family)
        costs = list(other_cost_lines(case))
        activities, dates, port_times, legs = voyage_activities(case, profile, quantity, gas_start(case), costs)
        prices = {key: number(case["fuel"][key].get("value"), key, ZERO) for key in GRADES}
        ledger = []
        for item in activities:
            line = _activity(item["name"], item["days"], hire, *item["rates"], prices,
                             port_da=item["port_da_usd"], extra=item.get("other_usd", ZERO))
            line.update({key: value for key, value in item.items()
                         if key not in {"name", "days", "rates", "port_da_usd", "other_usd"}})
            ledger.append(line)
        extra = sum((amount for _, amount in costs), ZERO)
        gas = case["gas"]
        payable = optional_mass(gas, "payable_mt", quantity, case)
        delivered = optional_mass(gas, "delivered_mt", quantity, case)
        unverified_operations = [side for side in ("load", "discharge")
                                 if not case["ports"][side].get("terminal_reference")]
        if not str(profile.get("hire_source") or "").strip() or not has_date(profile.get("hire_observed_on")):
            unverified_operations.append("HIRE_QUOTATION")
        elif case["sources"].get(f"profiles.{family}.hire_usd_day", {}).get("status") == "gas_market_proxy":
            unverified_operations.append("HIRE_MARKET_PROXY")
        result.update(feasible=True, payable_mt=payable, delivered_mt=delivered, legs=legs,
                      voyage_scope=AMMONIA_VOYAGE_SCOPE, payable_basis=gas["payable_basis"],
                      unverified_operations=unverified_operations,
                      vlsfo_mt=sum((row["vlsfo_mt"] for row in ledger), ZERO),
                      lsmgo_mt=sum((row["lsmgo_mt"] for row in ledger), ZERO),
                      laden_days=legs["laden"]["days"],
                      status="PROVISIONAL" if unverified_operations else cap["status"])
        sea = legs["laden"]["days"]
        return summarize(result, ledger, payable, case, hire, sea, dates, port_times, extra)
    except (ValueError, KeyError, TypeError, OverflowError) as error:
        return {**result, "feasible": False, "status": "INPUT_ERROR", "error": str(error)}


def optional_mass(gas, field, quantity, case):
    if field == "payable_mt" and gas.get("payable_basis") == "loaded":
        return quantity
    if field == "delivered_mt" and gas.get(field) is None:
        return None
    if field == "payable_mt" and gas.get("payable_basis") != "contract_ratio":
        raise ValueError("INVALID_PAYABLE_BASIS")
    nominal = positive(case["cargo_mt"], "cargo_mt")
    basis = positive(gas.get(field), field)
    if field == "delivered_mt" and basis > nominal:
        raise ValueError("DELIVERED_MASS_EXCEEDS_LOADED")
    return basis * quantity / nominal


def calculate_gas(case, vessel_class):
    gas_density(case)
    with localcontext() as context:
        context.prec = 40
        qs = quantities(case["cargo_mt"], case["tolerance_percent"])
        families = vessel_families(case)
        if vessel_class not in (None, "auto", *families):
            raise ValueError("UNSUPPORTED_COMMODITY_OR_CLASS")
        requested = vessel_class in families
        screen = None if requested else screen_vessel(case, qs)
        selected = vessel_class if requested else screen["vessel_class"]
        results = {selected: {label: gas_scenario(case, selected, quantity) for label, quantity in qs.items()}}
        return {"formula_version": GAS_FORMULA, "quantities": qs, "classes": results, "vessel_class": selected,
                "vessel_selection": "requested" if requested else "auto",
                "selection_basis": screen.get("selection_basis") if screen else None}


def validate_case_structure(case):
    """Check compatibility without requiring a draft to be ready for calculation."""
    if (not isinstance(case, dict) or not isinstance(case.get("ports"), dict)
            or set(case["ports"]) != {"load", "discharge"}
            or not all(isinstance(port, dict) for port in case["ports"].values())
            or not isinstance(case.get("profiles"), dict) or not isinstance(case.get("fuel"), dict)
            or not all(isinstance(profile, dict) for profile in case["profiles"].values())
            or not all(isinstance(case["fuel"].get(grade), dict) for grade in GRADES)
            or not isinstance(case.get("other_costs"), list)):
        raise ValueError("INVALID_CASE_STRUCTURE")
    if case.get("schema") not in SUPPORTED_SCHEMAS:
        raise ValueError("UNSUPPORTED_CASE_VERSION_USE_NEW_FREIGHT_CASE")
    laycan_date(case)
    expected_terms = terms_catalog(case.get("terms_version"))
    if (case.get("formula_version") not in ("FD.1", "FD.2", *CLASS_HIRE_FORMULAS)
            or case.get("terms_snapshot") != json.loads(json.dumps(expected_terms))):
        raise ValueError("FORMULA_OR_TERMS_VERSION_MISMATCH")
    if (case.get("currency") != "USD"
            or (case.get("commodity") != AMMONIA and case.get("sf_unit") != "m3/MT")):
        raise ValueError("INCOMPATIBLE_CASE_UNITS")
    if (case.get("commodity") not in COMMODITIES or set(case["profiles"]) != set(vessel_families(case))
            or (case.get("commodity") == AMMONIA and case["formula_version"] not in GAS_FORMULAS)
            or (case["formula_version"] == GAS_FORMULA and case.get("commodity") != AMMONIA)):
        raise ValueError("UNSUPPORTED_COMMODITY_OR_CLASS")
    if case["formula_version"] in CLASS_HIRE_FORMULAS:
        if not all("hire_usd_day" in profile for profile in case["profiles"].values()):
            raise ValueError("CLASS_HIRE_REQUIRED")
    elif any("hire_usd_day" in profile for profile in case["profiles"].values()):
        raise ValueError("LEGACY_CLASS_HIRE_NOT_SUPPORTED")
    if case.get("commission_fraction") != "0":
        raise ValueError("COMMISSION_MUST_BE_ZERO")
    choice = case.get("vessel_choice")
    if choice is not None and (not isinstance(choice, str) or choice not in case["profiles"]):
        raise ValueError("UNSUPPORTED_COMMODITY_OR_CLASS")
    if case.get("vessel_selection_policy") not in (None, FULL_TOLERANCE_SELECTION):
        raise ValueError("INVALID_VESSEL_SELECTION_POLICY")
    if case.get("capacity_policy") is not None and (
            case.get("capacity_policy") != CAPACITY_POLICY or not supports_full_tolerance_selection(case)):
        raise ValueError("INVALID_CAPACITY_POLICY")
    for port in case["ports"].values():
        if not all(isinstance(port.get(key), str) and port[key] for key in ("name", "country")):
            raise ValueError("INVALID_PORT_STRUCTURE")
        if is_current_gas(case):
            continue
        if port.get("terms") not in expected_terms or port.get("time_basis") not in ("factor", "calendar"):
            raise ValueError("INVALID_PORT_TERMS_OR_RATE")
        if case["formula_version"] == "FD.1" and "time_margin_percent" in port:
            raise ValueError("FD1_MARGIN_NOT_SUPPORTED")
    if is_current_gas(case):
        if (not isinstance(case.get("gas"), dict) or
                not isinstance(case["gas"].get("laden"), dict) or
                not all(isinstance(port.get("calendar"), dict) for port in case["ports"].values()) or
                not all(isinstance(profile.get("port_fuel_modes"), dict) and
                        all(isinstance(rates, dict) for rates in profile["port_fuel_modes"].values())
                        for profile in case["profiles"].values())):
            raise ValueError("INVALID_GAS_CASE_STRUCTURE")
        gas_density(case)


def calculate(case, *, vessel_class=None):
    validate_case_structure(case)
    load, discharge = case["ports"]["load"], case["ports"]["discharge"]
    if (load["name"], load["country"]) == (discharge["name"], discharge["country"]):
        raise ValueError("SAME_PORT")
    if is_current_gas(case):
        return calculate_gas(case, vessel_class)
    if number(case["distance_nm"], "distance_nm") <= 0:
        raise ValueError("INVALID_DISTANCE")
    timestamp(case["start_at"])
    for port in case["ports"].values():
        if number(port["rate_mt_day"], "handling_rate") <= 0:
            raise ValueError("INVALID_PORT_TERMS_OR_RATE")
        if case["formula_version"] != "FD.1":
            number(port.get("time_margin_percent"), "time_margin_percent", ZERO)
    if case.get("selling_freight_usd_mt") is not None:
        number(case["selling_freight_usd_mt"], "selling_freight_usd_mt", ZERO)
    with localcontext() as context:
        context.prec = 40
        qs = quantities(case["cargo_mt"], case["tolerance_percent"])
        prices = {key: number(case["fuel"][key]["value"], key, ZERO) for key in GRADES}
        screen = screen_vessel(case, qs) if vessel_class == "auto" else None
        selected = screen["vessel_class"] if screen else vessel_class
        families = (selected,) if selected is not None else case["profiles"]
        results = {}
        for family in families:
            if family not in case["profiles"]:
                raise ValueError("UNSUPPORTED_COMMODITY_OR_CLASS")
            profile = case["profiles"][family]
            results[family] = {}
            for label, quantity in qs.items():
                try:
                    results[family][label] = _scenario(case, family, profile, quantity, prices)
                except (ValueError, KeyError, TypeError) as error:
                    results[family][label] = {"vessel_class": family, "cargo_mt": quantity,
                        "feasible": False, "status": "INPUT_ERROR", "error": str(error), "ledger": []}
        result = {"formula_version": case["formula_version"], "quantities": qs, "classes": results}
        if selected is not None:
            result["vessel_class"] = selected
            result["vessel_selection"] = "auto" if vessel_class == "auto" else "requested"
        if screen and "selection_basis" in screen:
            result["selection_basis"] = screen["selection_basis"]
        return result


def freight_delta(value, base):
    return number(value) - number(base)
