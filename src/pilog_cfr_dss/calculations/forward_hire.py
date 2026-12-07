"""Select a monthly forward benchmark using the case's recorded market date."""
from calendar import monthrange
from datetime import date
from decimal import Decimal

from pilog_cfr_dss.models.freight_desk import AMMONIA
from pilog_cfr_dss.validation.numbers import number

FORWARD_SERIES = {"Handysize": "HS7TC", "Supramax": "S10TC", "Ultramax": "S10TC"}


def add_months(day, count):
    year, month = divmod(day.year * 12 + day.month - 1 + count, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def laycan_date(case):
    value = case.get("laycan_on")
    if value is None:
        return None
    try:
        day = date.fromisoformat(value)
        if type(value) is str and day.isoformat() == value:
            return day
    except (ValueError, TypeError):
        pass
    raise ValueError("INVALID_LAYCAN_DATE")


def monthly_point(market, family, month):
    series = FORWARD_SERIES[family]
    providers = ("ifchor", "freightx") if family == "Supramax" else ("freightx",)
    candidates = []
    for key in providers:
        snapshot = market.get(key) or {}
        quote = snapshot.get("series", {}).get(series, {}).get(month)
        if quote is None:
            continue
        try:
            if number(quote["usd_day"]) <= 0:
                continue
        except (ValueError, KeyError, TypeError):
            continue
        candidates.append({
            **quote, "month": month, "series": series, "unit": "USD/day",
            "provider": snapshot["provider"], "source_url": snapshot["source_url"],
            "observed_on": snapshot["observed_on"], "observed_at": snapshot.get("observed_at"),
            "fetched_at": snapshot["fetched_at"], "cached": bool(snapshot.get("cached")),
            "fallback": family == "Supramax" and key == "freightx",
        })
    return next((point for point in candidates if not point["cached"]), candidates[0] if candidates else None)


def forward_hire(case, family):
    """Return the prospective quote without replacing a stored spot/physical rate."""
    if case.get("commodity") == AMMONIA or family not in FORWARD_SERIES:
        return None
    # FD.3 stored the Ultramax profile under the Supramax key.
    market_family = "Ultramax" if case.get("formula_version") == "FD.3" and family == "Supramax" else family
    laycan = laycan_date(case)
    market = case.get("ffa_market") or {}
    if not market.get("valuation_on"):
        return {"status": "missing", "points": []} if laycan else None
    valuation = date.fromisoformat(market["valuation_on"])
    first, last = add_months(valuation, 1), add_months(valuation, 3)
    points = []
    for step in range(1, 4):
        month = add_months(valuation, step).isoformat()[:7]
        points.append(monthly_point(market, market_family, month) or {"month": month})
    context = {"valuation_on": valuation.isoformat(), "eligible_after": first.isoformat(),
               "eligible_through": last.isoformat(), "points": points, "status": "spot",
               "proxy": market_family == "Ultramax", "laycan_on": laycan.isoformat() if laycan else None,
               "checked_at": market.get("checked_at")}
    if laycan is None or laycan <= first:
        return context
    if laycan > last:
        return {**context, "status": "outside_horizon"}
    selected = next(point for point in points if point["month"] == laycan.isoformat()[:7])
    if case.get("sources", {}).get(f"profiles.{family}.hire_usd_day", {}).get("status") == "manual_override":
        return {**context, "status": "manual"}
    return {**context, "status": "applied" if selected.get("usd_day") else "missing", "selected": selected}
