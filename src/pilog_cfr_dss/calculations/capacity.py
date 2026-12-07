from __future__ import annotations

from decimal import Decimal
from datetime import date

from pilog_cfr_dss.validation.numbers import number

ZERO = Decimal(0)
DRAFT_CONDITIONS = {"load": "load_departure", "discharge": "discharge_arrival"}
CAPACITY_PROFILE_FIELDS = (
    "dwt_mt", "dwcc_mt", "non_cargo_allowance_mt", "bunkers_allowance_mt", "constants_allowance_mt",
    "summer_draft_m", "tpc_mt_cm", "grain_m3", "tank_m3", "tank_volume_basis", "usable_tank_fraction",
    "retained_heel_mt", "ammonia_cargo_limit_mt", "documented_limit_basis",
)


def optional_amount(fields, key, *, greater_than_zero=False):
    value = fields.get(key)
    if value in (None, ""):
        return None
    amount = number(value, key, ZERO)
    if greater_than_zero and amount == ZERO:
        raise ValueError("INVALID_RANGE:" + key)
    return amount


def optional_record(fields, key):
    value = fields.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("INVALID_CAPACITY_EVIDENCE")
    return value


def evidence_matches(evidence, status, condition):
    try:
        observed = evidence.get("observed_on")
        return bool(evidence.get("status") == status and str(evidence.get("source") or "").strip()
                    and evidence.get("condition") == condition
                    and isinstance(observed, str) and date.fromisoformat(observed).isoformat() == observed)
    except (AttributeError, ValueError):
        return False


def draft_capacity_scope(case, family, side):
    profile = case["profiles"][family]
    provenance = case.get("profile_source") or {}
    return {
        "family": family, "condition": DRAFT_CONDITIONS[side],
        "vessel_reference": (provenance.get("vessels") or {}).get(family),
        "profile_version": provenance.get("document_version"),
        "route": [[case["ports"][end]["name"], case["ports"][end]["country"]] for end in DRAFT_CONDITIONS],
        "draft_limit_m": case["ports"][side].get("draft_limit_m"),
        "profile": {key: profile.get(key) for key in CAPACITY_PROFILE_FIELDS},
        "density_mt_m3": case.get("gas", {}).get("density_mt_m3"),
    }


def weight_and_draft_constraints(case, profile, family, *, gas=False):
    """Compute independent bounds on new cargo, all in MT."""
    dwt = optional_amount(profile, "dwt_mt", greater_than_zero=True)
    dwcc = optional_amount(profile, "dwcc_mt")
    keys = ("non_cargo_allowance_mt",) if gas else ("bunkers_allowance_mt", "constants_allowance_mt")
    weights = [optional_amount(profile, key) for key in keys]
    if dwcc is not None and ((gas and weights[0] is not None) or
                             (not gas and any(value is not None for value in weights))):
        raise ValueError("CHOOSE_DWCC_OR_ALLOWANCE")
    if dwcc is not None and dwt is not None and dwcc > dwt:
        raise ValueError("INVALID_DWCC")
    allowance = sum(weights, ZERO) if all(value is not None for value in weights) else None
    weight = dwcc if dwcc is not None else dwt - allowance if dwt is not None and allowance is not None else None
    numeric = {"WEIGHT": weight, "GROSS_DWT": dwt if weight is None else None}
    evidence = optional_record(profile, "capacity_evidence")
    weight_evidence = optional_record(evidence, "weight")
    weight_inputs = {"dwt_mt": dwt, "dwcc_mt": dwcc, **dict(zip(keys, weights))}
    recorded_weights = optional_record(weight_evidence, "inputs")
    weight_verified = (weight is not None and evidence_matches(weight_evidence, "owner_confirmed", "restrictive_voyage_condition")
                       and all(optional_amount(recorded_weights, key) == value for key, value in weight_inputs.items()))
    pass_statuses = {"WEIGHT": "UNVERIFIED" if weight is None else "PASS" if weight_verified else "INDICATIVE_PASS",
                     "GROSS_DWT": "INDICATIVE_PASS" if weight is None and dwt is not None else "UNVERIFIED"}
    unresolved = [] if weight_verified else ["WEIGHT" if weight is None else "WEIGHT_BASIS"]
    methods = {}
    summer = optional_amount(profile, "summer_draft_m", greater_than_zero=True)
    tpc = optional_amount(profile, "tpc_mt_cm", greater_than_zero=True)
    for side, condition in DRAFT_CONDITIONS.items():
        key = "DRAFT_" + side.upper()
        port = case["ports"][side]
        draft = optional_amount(port, "draft_limit_m", greater_than_zero=True)
        supplied = optional_amount(port, "draft_cargo_limit_mt")
        scope = draft_capacity_scope(case, family, side)
        scoped = optional_record(optional_record(profile, "draft_cargo_limits"), side)
        if scoped.get("scope") != scope:
            scoped = {}
        documented = optional_amount(scoped, "limit_mt")
        manual = supplied if port.get("draft_capacity_scope") == scope else None
        confirmed = documented is not None and evidence_matches(scoped.get("evidence"), "owner_confirmed", condition)
        candidates = [(value, method) for value, method in
                      ((documented, "documented" if confirmed else "unverified"),
                       (manual, "manual")) if value is not None]
        # Gas TPC is usable only when supported for the same vessel/condition.
        # DWCC is already net, so it cannot stand in for the allowance in this estimate.
        if (draft is not None and summer is not None and tpc is not None
                and dwt is not None and allowance is not None and not confirmed
                and (not gas or evidence_matches(evidence.get("draft_tpc"), "owner_confirmed", condition))):
            candidates.append((dwt - allowance - max(ZERO, summer - draft) * 100 * tpc, "linear_TPC"))
        limit, method = min(candidates, default=(None, "not_modelled"), key=lambda entry: entry[0])
        numeric[key] = limit
        methods[side] = method
        pass_statuses[key] = ("PASS" if method == "documented" else "ESTIMATED_PASS" if method == "linear_TPC" else
                              "INDICATIVE_PASS" if limit is not None else "NOT_MODELLED")
        if method != "documented":
            unresolved.append(key)
    return numeric, pass_statuses, unresolved, methods


def capacity_result(cargo, required, constraints, pass_statuses, unresolved, *, essential_missing=(), incompatible=False):
    bounds = {code: max(ZERO, amount) if amount is not None else None for code, amount in constraints.items()}
    known = {code: amount for code, amount in bounds.items() if amount is not None}
    limit = min(known.values(), default=None)
    binding = [code for code in known if known[code] == limit]
    status = ("COMPATIBILITY_FAIL" if incompatible else
              "CAPACITY_FAIL" if limit is not None and cargo > limit else
              "INPUT_ERROR" if limit is None or essential_missing else
              "PROVISIONAL" if unresolved else "CALCULATED")
    checks = [{"code": code, "limit_mt": amount,
               "status": (pass_statuses.get(code, "UNVERIFIED") if amount is None else
                          "FAIL" if cargo > amount else pass_statuses.get(code, "PASS"))}
              for code, amount in bounds.items()]
    return {"status": status, "feasible": status in ("PROVISIONAL", "CALCULATED"),
            "requested_cargo_mt": cargo, "volume_required_m3": required, "limit_mt": limit,
            "capacity_limit_mt": limit, "binding": binding[0] if binding else None,
            "binding_constraint": binding[0] if binding else None, "binding_constraints": binding,
            "cargo_headroom_mt": max(ZERO, limit - cargo) if limit is not None else None,
            "excess_mt": max(ZERO, cargo - limit) if limit is not None else None,
            "intake_utilisation_pct": 100 * cargo / limit if limit else None,
            "constraints": bounds, "checks": checks, "missing_inputs": list(essential_missing),
            "unverified_checks": unresolved, "capacity_is_provisional": bool(unresolved)}


def refined_bulk_capacity(case, family, profile, cargo, sf):
    grain = optional_amount(profile, "grain_m3", greater_than_zero=True)
    if sf <= ZERO:
        raise ValueError("INVALID_STOWAGE_FACTOR")
    required = cargo * sf
    bounds, statuses, unresolved, methods = weight_and_draft_constraints(case, profile, family)
    result = capacity_result(cargo, required, {"VOLUME": grain / sf if grain is not None else None, **bounds},
                             statuses, unresolved, essential_missing=("grain_m3",) if grain is None else ())
    return {**result, "hold_utilisation_percent": required / grain * 100 if grain is not None else None,
            "draft_methods": methods}


def require_cargo_within_gross_dwt(cargo_mt: Decimal, dwt_mt: Decimal) -> None:
    """Reject impossible gross loads; passing does not establish DWCC."""
    if not cargo_mt.is_finite() or not dwt_mt.is_finite() or min(cargo_mt, dwt_mt) <= 0:
        raise ValueError('INVALID_CAPACITY_INPUT')
    if cargo_mt > dwt_mt:
        raise ValueError('CARGO_EXCEEDS_CASE_GROSS_DWT')


def deadweight_headroom_mt(dwt_mt: Decimal, bunkers_mt: Decimal, constants_mt: Decimal, cargo_mt: Decimal) -> Decimal:
    if min(dwt_mt, bunkers_mt, constants_mt, cargo_mt) < 0:
        raise ValueError("INVALID_CAPACITY_INPUT")
    return dwt_mt - bunkers_mt - constants_mt - cargo_mt


def gross_dwt_screen(dwt_mt: Decimal, cargo_mt: Decimal, min_dwt_mt: Decimal, max_dwt_mt: Decimal) -> tuple[bool, str]:
    """Preliminary class/cargo screen; not a safe-loading or availability certificate."""
    if min(dwt_mt, cargo_mt, min_dwt_mt, max_dwt_mt) < 0 or min_dwt_mt > max_dwt_mt:
        raise ValueError("INVALID_DWT_SCREEN_INPUT")
    if cargo_mt > max_dwt_mt:
        return False, "CARGO_EXCEEDS_CLASS_MAX_DWT"
    if not min_dwt_mt <= dwt_mt <= max_dwt_mt:
        return False, "CASE_VESSEL_OUTSIDE_CLASS_RANGE"
    if cargo_mt > dwt_mt:
        return False, "CARGO_EXCEEDS_CASE_GROSS_DWT"
    return True, "PRELIMINARY_DWT_SCREEN_PASS"


def bulk_capacity(profile: dict, cargo: Decimal, sf: Decimal, draft_limits: list) -> dict:
    """Weight/volume screen and labelled linear-TPC draft approximation."""
    from pilog_cfr_dss.validation.numbers import number
    grain = number(profile["grain_m3"], "grain_m3")
    if sf <= 0:
        raise ValueError("INVALID_STOWAGE_FACTOR")
    return cargo_limits(profile, cargo, draft_limits, usable_volume_m3=grain,
                        required_volume_m3=cargo * sf, volume_limit_mt=grain / sf)


def cargo_limits(profile, cargo, draft_limits, *, usable_volume_m3, required_volume_m3,
                 volume_limit_mt, certified_limit_mt=None):
    from pilog_cfr_dss.validation.numbers import number
    dwt = number(profile["dwt_mt"], "dwt_mt")
    allowance = sum((number(profile[key], key, Decimal(0))
                     for key in ("bunkers_allowance_mt", "constants_allowance_mt")), Decimal(0))
    if min(dwt, usable_volume_m3, cargo) <= 0 or allowance >= dwt:
        raise ValueError("INVALID_CARGO_CAPACITY")
    weight_limit = dwt - allowance
    limits = [number(x, "port_draft_m") for x in draft_limits if x is not None]
    reduction = Decimal(0)
    if limits:
        summer = number(profile["summer_draft_m"], "summer_draft_m")
        tpc = number(profile["tpc_mt_cm"], "tpc_mt_cm")
        if min(*limits, summer, tpc) <= 0:
            raise ValueError("INVALID_DRAFT_SCREEN")
        reduction = max(Decimal(0), summer - min(limits)) * 100 * tpc
    draft_limit = weight_limit - reduction
    limits_by_basis = {"VOLUME": volume_limit_mt, "DRAFT" if reduction > 0 else "WEIGHT": draft_limit}
    if certified_limit_mt is not None:
        limits_by_basis["DOCUMENTED_CARGO_LIMIT"] = number(certified_limit_mt, "batas muatan dokumen", Decimal(0))
    binding = min(limits_by_basis, key=limits_by_basis.get)
    capacity = limits_by_basis[binding]
    checks = [
        {"code": "WEIGHT", "status": "PASS" if cargo <= weight_limit else "FAIL", "limit_mt": weight_limit},
        {"code": "VOLUME", "status": "PASS" if cargo <= volume_limit_mt else "FAIL", "limit_mt": volume_limit_mt},
        {"code": "DRAFT", "status": ("NOT_MODELLED" if not limits else
         "FAIL" if cargo > draft_limit else "PARTIAL_ESTIMATE" if len(limits) < 2 else "ESTIMATED_PASS"),
         "limit_mt": draft_limit if limits else None},
    ]
    if certified_limit_mt is not None:
        checks.append({"code": "DOCUMENTED_CARGO_LIMIT",
                       "status": "PASS" if cargo <= limits_by_basis["DOCUMENTED_CARGO_LIMIT"] else "FAIL",
                       "limit_mt": limits_by_basis["DOCUMENTED_CARGO_LIMIT"]})
    return {"feasible": cargo <= capacity, "limit_mt": capacity,
            "binding": binding,
            "excess_mt": max(Decimal(0), cargo - max(Decimal(0), capacity)),
            "hold_utilisation_percent": required_volume_m3 / usable_volume_m3 * 100,
            "cargo_headroom_mt": max(Decimal(0), capacity - cargo),
            "volume_required_m3": required_volume_m3, "checks": checks,
            "draft_method": "linear_TPC_screen_not_loading_approval" if limits else "not_modelled"}
