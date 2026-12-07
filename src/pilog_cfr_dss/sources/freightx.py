"""Published Baltic spot hire assessments from FreightX."""
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re
from threading import Lock
from uuid import uuid4

import requests

from pilog_cfr_dss.sources.ffa import parse_freightx_forward


REPORT_URL = "https://freightx.gr/reports/"
RUNTIME_REPORTS = "runtime/freightx"
MAX_BYTES = 2_000_000
CACHE_LOCK = Lock()
ROUTE_BENCHMARKS = {
    "Handysize": {
        "HS1_38": "Skaw–Passero → Rio de Janeiro–Recalada",
        "HS2_38": "Skaw–Passero → Boston–Galveston",
        "HS3_38": "Rio de Janeiro–Recalada → Skaw–Passero",
        "HS4_38": "Brownsville–Key West, via Teluk AS atau pesisir utara Amerika Selatan → Skaw–Passero",
        "HS5_38": "Krabi–Campha, termasuk Malaysia, Indonesia, Filipina → Singapore–Japan, termasuk China",
        "HS6_38": "China Utara, Korea Selatan, Jepang → kawasan yang sama",
        "HS7_38": "China Utara, Korea Selatan, Jepang → Krabi–Campha, termasuk Malaysia, Indonesia, Filipina",
    },
    "Supramax": {
        "S1B": "Çanakkale, via Mediterania atau Laut Hitam → China–Korea Selatan",
        "S1C": "South West Pass, Teluk AS → Shanghai–Tokyo Bay",
        "S2": "Shanghai–Dalian → round voyage Australia atau trans-Pasifik → Shanghai–Dalian",
        "S3": "Shanghai–Dalian → Dakar–Douala",
        "S4A": "Teluk AS → Skaw–Passero",
        "S4B": "Skaw–Passero → Teluk AS",
        "S5": "Dakar–Douala, via pantai timur Amerika Selatan → Shanghai–Dalian",
        "S8": "Fuzhou–Fangcheng, termasuk Taiwan, via Indonesia → Chennai–Paradip",
        "S9": "Dakar–Douala, via pantai timur Amerika Selatan → Skaw–Passero",
        "S10": "Fuzhou–Fangcheng, termasuk Taiwan, via Indonesia → Fangcheng–Fuzhou",
        "S15": "Colombo, via Afrika Selatan → China–Korea Selatan",
    },
}
# These are cargo-leg comparables within the port catalog. The ship's delivery
# and redelivery remain distinct from the cargo ports.
PORT_AREAS = {
    "europe": {"Antwerp", "Brunsbuettel", "Lisbon", "Rouen", "Rotterdam", "Teesport"},
    "ecsa": {"Santos", "San Lorenzo", "Montevideo"},
    "us_gulf": {"New Orleans", "Donaldsonville", "Houston", "Texas City", "Point Comfort"},
    "us_gulf_ncsa": {"New Orleans", "Donaldsonville", "Houston", "Texas City", "Point Comfort", "Barranquilla", "Jose"},
    "med_black_sea": {"Arzew", "Batumi", "Constanta", "Damietta", "Mersa Al Brega", "Novorossiysk",
                      "Ravenna", "Trabzon", "Varna", "Yuzhnyy"},
    "sea": {"Bangkok", "Bontang", "Davao", "Hai Phong", "Kerteh", "Luwuk"},
    "indonesia": {"Bontang", "Luwuk"},
    "singapore_japan": {"Singapore", "Niihama", "Ningbo", "Qingdao", "Zhanjiang"},
    "north_asia": {"Qingdao", "Ulsan", "Niihama"},
    "north_china": {"Qingdao"},
    "shanghai_tokyo": {"Niihama", "Qingdao"},
    "china_korea": {"Ningbo", "Qingdao", "Ulsan", "Zhanjiang"},
    "east_india": {"Haldia", "Kakinada", "Paradip"},
    "west_africa": {"Onne"},
    "south_africa": {"Richards Bay"},
}
# S2 and S10 round-voyage quotes are kept without a one-way match.
CARGO_ROUTE_AREAS = {
    "HS1_38": ("europe", "ecsa"),
    "HS2_38": ("europe", "us_gulf"),
    "HS3_38": ("ecsa", "europe"),
    "HS4_38": ("us_gulf_ncsa", "europe"),
    "HS5_38": ("sea", "singapore_japan"),
    "HS6_38": ("north_asia", "north_asia"),
    "HS7_38": ("north_asia", "sea"),
    "S1B": ("med_black_sea", "china_korea"),
    "S1C": ("us_gulf", "shanghai_tokyo"),
    "S3": ("north_china", "west_africa"),
    "S4A": ("us_gulf", "europe"),
    "S4B": ("europe", "us_gulf"),
    "S5": ("ecsa", "north_china"),
    "S8": ("indonesia", "east_india"),
    "S9": ("ecsa", "europe"),

    "S15": ("south_africa", "china_korea"),
}

COMPOSITES = {"Handysize": "HS7TC", "Supramax": "S10TC", "Ultramax": "S11TC"}
DWT_BASIS = {"Handysize": 38200, "Supramax": 58328, "Ultramax": 63500}
REQUIRED = {"HS7TC", "S11TC"}
TITLE = re.compile(r'<h2[^>]*>\s*Baltic Exchange\s*\|\s*(\d{1,2} [A-Za-z]+ 20\d{2})\s*</h2>', re.I)
DATA = re.compile(r"\bconst\s+routes\s*=\s*(?=\{)")


def parse_report(html, fetched_at):
    titles = set(TITLE.findall(html))
    tables = list(DATA.finditer(html))
    if len(titles) != 1 or len(tables) != 1:
        raise ValueError("Tabel spot Baltic FreightX tidak ditemukan.")
    observed = datetime.strptime(titles.pop(), "%d %B %Y").date()
    if observed > fetched_at.date():
        raise ValueError("Tanggal laporan FreightX belum berlaku.")
    groups, _ = json.JSONDecoder(parse_float=Decimal).raw_decode(html[tables[0].end():])
    series = {}
    for group in ("Handysize", "Supramax", "Ultramax"):
        for code, label, basis, value, _ in groups.get(group, []):
            if code in ("HS7TC", "S10TC", "S11TC"):
                vessel = next(key for key, candidate in COMPOSITES.items() if candidate == code)
            elif code in ROUTE_BENCHMARKS["Handysize"]:
                vessel = "Handysize"
            elif re.fullmatch(r"S[0-9]+[A-Z]?_(?:58|63)", code) and code.split("_")[0] in ROUTE_BENCHMARKS["Supramax"]:
                vessel = "Supramax" if code.endswith("_58") else "Ultramax"
            else:
                continue
            accepted_dwt = {DWT_BASIS[vessel], 58000} if vessel == "Supramax" else {DWT_BASIS[vessel]}
            match = re.fullmatch(r"([0-9,]+) DWT", basis, re.I)
            if (code in series or not match or int(match[1].replace(",", "")) not in accepted_dwt
                    or type(value) not in (int, Decimal) or not Decimal(value).is_finite() or value <= 0):
                raise ValueError(f"Seri FreightX tidak valid ({code}).")
            series[code] = {"value": format(Decimal(value).normalize(), "f"), "unit": "USD/day",
                            "label": label, "basis_dwt_mt": int(match[1].replace(",", ""))}
    if not REQUIRED <= series.keys():
        raise ValueError("Seri HS7TC dan S11TC FreightX belum lengkap.")
    return {"provider": "FreightX", "source_url": REPORT_URL, "source_sha256": sha256(html.encode()).hexdigest(),
            "observed_on": observed.isoformat(), "fetched_at": fetched_at.isoformat(), "series": series}


def benchmark_quote(snapshot, code):
    item = snapshot.get("series", {}).get(code)
    if not isinstance(item, dict) or item.get("unit") != "USD/day":
        return None
    value = item.get("value")
    if (not isinstance(value, str) or not re.fullmatch(r"\d+(?:\.\d+)?", value)
            or Decimal(value) <= 0):
        return None
    return item


def _save(path, snapshot):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _valid(snapshot):
    return (snapshot["provider"] == "FreightX" and snapshot["source_url"] == REPORT_URL
            and re.fullmatch(r"[0-9a-f]{64}", snapshot["source_sha256"])
            and datetime.fromisoformat(snapshot["observed_on"]).date() <= datetime.now(timezone.utc).date()
            and datetime.fromisoformat(snapshot["fetched_at"]).tzinfo is not None
            and all(benchmark_quote(snapshot, code) for code in REQUIRED))


def snapshot_order(snapshot):
    if isinstance(snapshot, dict) and snapshot.get("provider") == "FreightX":
        observed, fetched = snapshot.get("observed_on"), snapshot.get("fetched_at")
        if isinstance(observed, str) and isinstance(fetched, str):
            return observed, fetched
    return "", ""


def latest_report(root):
    candidates = []
    for directory in (root / "data/market_snapshots/freightx", root / RUNTIME_REPORTS):
        for path in directory.glob("tc-rates_*.json"):
            try:
                snapshot = json.loads(path.read_text(encoding="utf-8"))
                if _valid(snapshot):
                    candidates.append(snapshot)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
    return max(candidates, key=snapshot_order, default=None)


def fetch_report():
    with requests.get(REPORT_URL, timeout=(4, 8), stream=True,
                      headers={"User-Agent": "PILOG Freight Desk/1.0", "Cache-Control": "no-cache"}) as response:
        response.raise_for_status()
        if "text/html" not in response.headers.get("Content-Type", ""):
            raise ValueError("Format laporan FreightX berubah.")
        body = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            body.extend(chunk)
            if len(body) > MAX_BYTES:
                raise ValueError("Halaman FreightX melebihi batas ukuran.")
    html = body.decode("utf-8")
    now = datetime.now(timezone.utc)
    try:
        curve = {**parse_freightx_forward(html, now), "source_sha256": sha256(body).hexdigest()}
    except (ValueError, TypeError, AttributeError):
        curve = None
    try:
        snapshot = parse_report(html, now)
    except (ValueError, KeyError, TypeError, AttributeError):
        if curve is None:
            raise
        snapshot = {}
    return {**snapshot, "ffa_curve": curve} if curve else snapshot


def refresh_report(root):
    try:
        snapshot = fetch_report()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return latest_report(root)
    with CACHE_LOCK:
        cached = latest_report(root)
        curve = snapshot.get("ffa_curve")
        if snapshot_order(cached) > snapshot_order(snapshot):
            snapshot = {**cached}
        saved_curve = (cached or {}).get("ffa_curve")
        if saved_curve and (not curve or saved_curve["observed_on"] > curve["observed_on"]):
            curve = {**saved_curve, "cached": True}
        if curve:
            snapshot["ffa_curve"] = curve
        if not snapshot_order(snapshot)[0]:
            return snapshot
        try:
            _save(root / RUNTIME_REPORTS / "tc-rates_latest.json", snapshot)
        except OSError:
            pass
    return snapshot


def select_benchmark(snapshot, family, load, discharge):
    routes = ROUTE_BENCHMARKS["Handysize" if family == "Handysize" else "Supramax"]
    candidates = [code for code, (loading, discharging) in CARGO_ROUTE_AREAS.items()
                  if code in routes and load.get("name") in PORT_AREAS[loading]
                  and discharge.get("name") in PORT_AREAS[discharging]]
    route = candidates[0] if len(candidates) == 1 else None
    suffix = {"Handysize": "", "Supramax": "_58", "Ultramax": "_63"}[family]
    route_code = route + suffix if route else None
    if route_code and benchmark_quote(snapshot, route_code):
        return route_code, "route_benchmark", routes[route]
    if benchmark_quote(snapshot, COMPOSITES[family]):
        return COMPOSITES[family], "class_average", "Rata-rata kelas"
    if family == "Supramax":
        if route and benchmark_quote(snapshot, route + "_63"):
            return route + "_63", "class_proxy", "Estimasi dari rute Ultramax 63.500 DWT"
        return COMPOSITES["Ultramax"], "class_proxy", "Estimasi dari rata-rata Ultramax 63.500 DWT"
    return None
