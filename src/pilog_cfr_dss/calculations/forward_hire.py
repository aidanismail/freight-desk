"""Select a monthly forward benchmark using the case's recorded market date."""
from calendar import monthrange
from datetime import date
from pilog_cfr_dss.models.freight_desk import AMMONIA
from pilog_cfr_dss.validation.numbers import number

FORWARD_SERIES = {"Handysize": "HS7TC", "Supramax": "S10TC", "Ultramax": "S10TC"}
FORWARD_HORIZON_MONTHS = 12
PROVIDERS = {
    "Handysize": ("freightx", "braemar", "ifchor"),
    "Supramax": ("ifchor", "freightx", "braemar"),
    "Ultramax": ("freightx", "ifchor", "braemar"),
}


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


def period_quotes(market, family, period, providers):
    series = FORWARD_SERIES[family]
    candidates = []
    for key in providers:
        snapshot = market.get(key) or {}
        quote = snapshot.get("series", {}).get(series, {}).get(period)
        if quote is None:
            continue
        try:
            if number(quote["usd_day"]) <= 0:
                continue
        except (ValueError, KeyError, TypeError):
            continue
        candidates.append({
            **quote, "series": series, "unit": "USD/day",
            "provider": snapshot["provider"], "source_url": snapshot["source_url"],
            "observed_on": snapshot["observed_on"], "observed_at": snapshot.get("observed_at"),
            "fetched_at": snapshot["fetched_at"], "cached": bool(snapshot.get("cached")),
            "fallback": family == "Supramax" and key != "ifchor",
            **({"delay_minutes": snapshot["delay_minutes"]} if snapshot.get("delay_minutes") else {}),
        })
    return [quote for quote in candidates if not quote["cached"]] or candidates


def bounds(quotes):
    observations = []
    for quote in quotes:
        for kind in ("bid", "offer", "usd_day"):
            if kind not in quote:
                continue
            try:
                price = number(quote[kind])
                if price > 0:
                    observations.append((price, kind, quote))
            except (ValueError, TypeError):
                continue
    result = {}
    for name, extreme in (("low", min), ("high", max)):
        price, kind, quote = extreme(observations, key=lambda row: row[0])
        result[name] = {"usd_day": str(price), "quote_kind": kind, **{
            key: quote[key] for key in ("provider", "source_url", "observed_on", "observed_at",
                                        "fetched_at", "cached", "delay_minutes") if key in quote
        }}
    return result


def monthly_point(market, family, month, *, extended):
    if not extended:
        providers = ("ifchor", "freightx") if family == "Supramax" else ("freightx",)
        quotes = period_quotes(market, family, month, providers)
        return {**quotes[0], "month": month} if quotes else {"month": month}
    period = month
    quotes = period_quotes(market, family, period, PROVIDERS[family])
    if not quotes:
        year, month_number = month.split("-")
        period = f"{year}-Q{(int(month_number) - 1) // 3 + 1}"
        quotes = period_quotes(market, family, period, PROVIDERS[family])
    if not quotes:
        return {"month": month}
    return {**quotes[0], "month": month, "contract_period": period, "range": bounds(quotes),
            "source_count": len(quotes)}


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
    # Existing saved packages keep the horizon and rate selection they used.
    extended = market.get("horizon_months") == FORWARD_HORIZON_MONTHS
    months = FORWARD_HORIZON_MONTHS if extended else 3
    first, last = add_months(valuation, 1), add_months(valuation, months)
    points = []
    for step in range(1, months + 1):
        month = add_months(valuation, step).isoformat()[:7]
        points.append(monthly_point(market, market_family, month, extended=extended))
    context = {"valuation_on": valuation.isoformat(), "eligible_after": first.isoformat(),
               "eligible_through": last.isoformat(), "points": points, "status": "spot",
               "proxy": market_family == "Ultramax", "laycan_on": laycan.isoformat() if laycan else None,
               "checked_at": market.get("checked_at")}
    if extended:
        context.update(horizon_months=months, source_status=market.get("source_status", {}))
    if laycan is None or laycan <= first:
        return context
    if laycan > last:
        return {**context, "status": "outside_horizon"}
    selected = next(point for point in points if point["month"] == laycan.isoformat()[:7])
    if case.get("sources", {}).get(f"profiles.{family}.hire_usd_day", {}).get("status") == "manual_override":
        return {**context, "status": "manual"}
    return {**context, "status": "applied" if selected.get("usd_day") else "missing", "selected": selected}
