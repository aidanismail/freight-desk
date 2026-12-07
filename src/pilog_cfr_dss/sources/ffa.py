"""Published monthly dry-bulk FFA quotes, separated from spot hire."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
from threading import Lock
from urllib.parse import urljoin
from uuid import uuid4

import requests

IFCHOR_URL = "https://ffa.ifchorgalbraiths.com/"
IFCHOR_DATA = urljoin(IFCHOR_URL, "api/data")
FREIGHTX_URL = "https://freightx.gr/reports/"
FFA_TITLE = re.compile(r"<h2[^>]*>\s*FFA Forward Curves\s*\|\s*(\d{1,2} [A-Za-z]+ 20\d{2})\s*</h2>", re.I)
FFA_QUOTES = re.compile(r"\bconst\s+ffaQuotes\s*=\s*(?=\{)")
MONTH = re.compile(r"([a-z]{3})[ -](\d{2})", re.I)
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
MAX_BYTES = 1_000_000
CACHE_LOCK = Lock()


def monthly_quotes(rows):
    quotes, duplicates = {}, set()
    for label, bid, offer in rows:
        match = MONTH.fullmatch(str(label).strip())
        if not match or match[1].lower() not in MONTHS:
            continue
        month = f"20{match[2]}-{MONTHS.index(match[1].lower()) + 1:02}"
        try:
            low, high = (Decimal(str(value).replace(",", "")) for value in (bid, offer))
            if not (low.is_finite() and high.is_finite() and 0 < low <= high):
                continue
        except (InvalidOperation, ValueError):
            continue
        if month in quotes:
            duplicates.add(month)
        quotes[month] = {"bid": str(low), "offer": str(high), "usd_day": str((low + high) / 2)}
    return {month: quote for month, quote in quotes.items() if month not in duplicates}


def parse_freightx_forward(html, fetched_at):
    dates, tables = set(FFA_TITLE.findall(html)), list(FFA_QUOTES.finditer(html))
    if len(dates) != 1 or len(tables) != 1:
        raise ValueError("FREIGHTX_FFA_NOT_FOUND")
    observed = datetime.strptime(dates.pop(), "%d %B %Y").date()
    if observed > fetched_at.date():
        raise ValueError("INVALID_FFA_DATE")
    groups, _ = json.JSONDecoder(parse_float=Decimal).raw_decode(html[tables[0].end():])
    series = {code: monthly_quotes(row for row in groups.get(group, []) if isinstance(row, list) and len(row) == 3)
              for group, code in (("hdy", "HS7TC"), ("smx", "S10TC"))}
    if not any(series.values()):
        raise ValueError("FREIGHTX_FFA_NOT_FOUND")
    return {"provider": "FreightX", "source_url": FREIGHTX_URL, "observed_on": observed.isoformat(),
            "fetched_at": fetched_at.isoformat(), "series": series}


def parse_ifchor_forward(body, fetched_at):
    data = json.loads(body, parse_float=Decimal)
    observed = datetime.fromisoformat(data["email_datetime"].replace("Z", "+00:00"))
    if observed.tzinfo is None or observed.date() > fetched_at.date():
        raise ValueError("INVALID_FFA_DATE")
    quotes = data["ffas"]
    rows = [(label, quotes.get(f"smx-qbid-{key}"), quotes.get(f"smx-qoffer-{key}"))
            for key, label in quotes.items() if re.fullmatch(r"period\d+", key)]
    series = monthly_quotes(rows)
    if not series:
        raise ValueError("IFCHOR_FFA_NOT_FOUND")
    return {"provider": "IFCHOR Galbraiths", "source_url": IFCHOR_URL, "observed_on": observed.date().isoformat(),
            "observed_at": observed.isoformat(), "fetched_at": fetched_at.isoformat(),
            "source_sha256": sha256(body).hexdigest(), "series": {"S10TC": series}}


def refresh_ifchor(root, now):
    path = root / "runtime/ffa/ifchor.json"
    try:
        with requests.get(IFCHOR_DATA, headers={"X-Requested-With": "XMLHttpRequest", "Cache-Control": "no-cache"},
                          timeout=(4, 8), stream=True) as response:
            response.raise_for_status()
            if "application/json" not in response.headers.get("Content-Type", ""):
                raise ValueError("INVALID_IFCHOR_RESPONSE")
            body = bytearray()
            for chunk in response.iter_content(chunk_size=32768):
                body.extend(chunk)
                if len(body) > MAX_BYTES:
                    raise ValueError("INVALID_IFCHOR_RESPONSE")
        current = parse_ifchor_forward(body, now)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        current = None
    with CACHE_LOCK:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if cached.get("provider") != "IFCHOR Galbraiths" or cached.get("source_url") != IFCHOR_URL:
                cached = None
        except (OSError, ValueError, AttributeError):
            cached = None
        if cached and (not current or cached.get("observed_at", "") > current["observed_at"]):
            return {**cached, "cached": True}
        if current:
            temporary = path.with_suffix(f".{uuid4().hex}.tmp")
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary.write_text(json.dumps(current), encoding="utf-8")
                temporary.replace(path)
            except OSError:
                pass
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
    return current
