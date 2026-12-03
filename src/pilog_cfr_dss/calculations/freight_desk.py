"""Deterministic dry-bulk and ammonia calculator shared by UI, CLI and matrix."""
from decimal import Decimal, ROUND_CEILING, localcontext
import json
from pilog_cfr_dss.calculations.capacity import bulk_capacity, cargo_limits
from pilog_cfr_dss.calculations.voyage_days import sea_days
from pilog_cfr_dss.calculations.costs import daily_cost_usd
from pilog_cfr_dss.calculations.fuel import fuel_cost_usd, sea_fuel_mt
from pilog_cfr_dss.calculations.port_time import advance, port_duration
from pilog_cfr_dss.models.freight_desk import (
    AMMONIA, AMMONIA_DENSITY_MT_M3, CLASS_HIRE_FORMULAS, COMMODITIES, FORMULA,
    GAS_FILL_FRACTION, SCHEMA, terms_catalog, vessel_families,
)
from pilog_cfr_dss.validation.numbers import number, timestamp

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


def cargo_capacity(case, profile, quantity):
    drafts = [case["ports"][side]["draft_limit_m"] for side in ("load", "discharge")]
    if case.get("commodity") == AMMONIA:
        tank, _ = ammonia_volume_limit(profile)
        density = Decimal(AMMONIA_DENSITY_MT_M3)
        return cargo_limits(profile, quantity, drafts, usable_volume_m3=tank,
                            required_volume_m3=quantity / density, volume_limit_mt=tank * density,
                            certified_limit_mt=profile["ammonia_cargo_limit_mt"])
    return bulk_capacity(profile, quantity, number(case["stowage_factor_m3_mt"], "SF"), drafts)


def screen_nominal_vessel(case, quantity, vessel_class="auto"):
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


def _scenario(case, family, profile, quantity, prices):
    load, discharge = case["ports"]["load"], case["ports"]["discharge"]
    if case.get("commodity") == AMMONIA:
        _, limit = ammonia_volume_limit(profile)
        if quantity > limit:
            return {"vessel_class": family, "cargo_mt": quantity, "feasible": False, "ledger": [],
                    "status": "CAPACITY_FAIL", "capacity": {"limit_mt": limit, "excess_mt": quantity - limit}}
    cap = cargo_capacity(case, profile, quantity)
    result = {"vessel_class": family, "cargo_mt": quantity, "capacity": cap,
              "feasible": cap["feasible"], "ledger": [], "status": "CAPACITY_FAIL" if not cap["feasible"] else "CALCULATED"}
    if not cap["feasible"]:
        return result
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
    return_days = ZERO
    if case["commodity"] == AMMONIA:
        return_days = sea_days(number(case["distance_nm"], "distance_nm"),
                               number(profile["ballast_speed_knots"], "kecepatan ballast"))
        ledger.append(_activity("Laut ballast", return_days, hire,
                                number(profile["ballast_vlsfo_mt_day"], "VLSFO ballast", ZERO),
                                number(profile["ballast_lsmgo_mt_day"], "LSMGO ballast", ZERO), prices))
    if delay:
        ledger.append(_activity("Bunker delay", delay, hire, port_v, port_m, prices))
    extra = ZERO
    cost_ids = set()
    for item in case["other_costs"]:
        if not item.get("id") or item["id"] in cost_ids or item.get("unit") != "USD":
            raise ValueError("INVALID_OR_DUPLICATE_OTHER_COST")
        cost_ids.add(item["id"])
        extra += number(item["amount"], item["id"], ZERO)
    if extra:
        ledger.append(_activity("Biaya lain", ZERO, hire, ZERO, ZERO, prices, extra=extra))
    days = sum((x["days"] for x in ledger), ZERO)
    hire_total = sum((x["hire_usd"] for x in ledger), ZERO)
    expenses = sum((x["bunker_usd"] + x["port_da_usd"] + x["other_usd"] for x in ledger), ZERO)
    total = expenses + hire_total
    freight = total / quantity
    minimum = freight.quantize(Decimal(".01"), rounding=ROUND_CEILING)
    quoted = case.get("selling_freight_usd_mt")
    commercial = None
    if quoted is not None:
        rate = number(quoted, "selling_freight_usd_mt", ZERO)
        revenue = rate * quantity  # commission fixed at 0% by approved policy
        surplus = revenue - total
        commercial = {"selling_freight_usd_mt": rate, "net_freight_revenue_usd": revenue,
                      "surplus_usd": surplus, "tce_usd_day": (revenue - expenses) / days,
                      "rate_change_to_break_even": max(ZERO, minimum - rate),
                      "shortfall_usd": max(ZERO, -surplus)}
    result.update(ledger=ledger, port_times=port_times, days=days, sea_days=sea + return_days, hire_rate_usd_day=hire, hire_usd=hire_total,
                  voyage_expenses_usd=expenses, total_usd=total, freight_usd_mt=freight,
                  minimum_offer_usd_mt=minimum, commercial=commercial, timeline=dates,
                  bunker_usd=sum((x["bunker_usd"] for x in ledger), ZERO),
                  port_da_usd=sum((x["port_da_usd"] for x in ledger), ZERO),
                  other_usd=extra)
    return result


def validate_case_structure(case):
    """Check compatibility without requiring a draft to be ready for calculation."""
    if (not isinstance(case, dict) or not isinstance(case.get("ports"), dict)
            or set(case["ports"]) != {"load", "discharge"}
            or not all(isinstance(port, dict) for port in case["ports"].values())
            or not isinstance(case.get("profiles"), dict) or not isinstance(case.get("fuel"), dict)
            or not all(isinstance(profile, dict) for profile in case["profiles"].values())
            or not all(isinstance(case["fuel"].get(grade), dict) for grade in ("VLSFO", "LSMGO"))
            or not isinstance(case.get("other_costs"), list)):
        raise ValueError("INVALID_CASE_STRUCTURE")
    if case.get("schema") != SCHEMA:
        raise ValueError("UNSUPPORTED_CASE_VERSION_USE_NEW_FREIGHT_CASE")
    expected_terms = terms_catalog(case.get("terms_version"))
    if (case.get("formula_version") not in ("FD.1", "FD.2", *CLASS_HIRE_FORMULAS)
            or case.get("terms_snapshot") != json.loads(json.dumps(expected_terms))):
        raise ValueError("FORMULA_OR_TERMS_VERSION_MISMATCH")
    if (case.get("currency") != "USD"
            or (case.get("commodity") != AMMONIA and case.get("sf_unit") != "m3/MT")):
        raise ValueError("INCOMPATIBLE_CASE_UNITS")
    if (case.get("commodity") not in COMMODITIES or set(case["profiles"]) != set(vessel_families(case))
            or (case.get("commodity") == AMMONIA and case["formula_version"] != FORMULA)):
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
    for port in case["ports"].values():
        if not all(isinstance(port.get(key), str) and port[key] for key in ("name", "country")):
            raise ValueError("INVALID_PORT_STRUCTURE")
        if port.get("terms") not in expected_terms or port.get("time_basis") not in ("factor", "calendar"):
            raise ValueError("INVALID_PORT_TERMS_OR_RATE")
        if case["formula_version"] == "FD.1" and "time_margin_percent" in port:
            raise ValueError("FD1_MARGIN_NOT_SUPPORTED")


def calculate(case, *, vessel_class=None):
    validate_case_structure(case)
    load, discharge = case["ports"]["load"], case["ports"]["discharge"]
    if (load["name"], load["country"]) == (discharge["name"], discharge["country"]):
        raise ValueError("SAME_PORT")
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
        prices = {key: number(case["fuel"][key]["value"], key, ZERO) for key in ("VLSFO", "LSMGO")}
        selected = screen_nominal_vessel(case, qs["nominal"])["vessel_class"] if vessel_class == "auto" else vessel_class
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
        return result


def freight_delta(value, base):
    return number(value) - number(base)
