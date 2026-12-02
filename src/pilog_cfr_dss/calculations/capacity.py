from __future__ import annotations

from decimal import Decimal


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
