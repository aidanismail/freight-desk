"""Import dated FIS dry-bulk time-charter assessments from approved reports."""
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from uuid import uuid4

import requests
from pypdf import PdfReader
from pypdf.errors import PdfReadError


CLASS_CODES = {"Handysize": "HS7TC", "Supramax": "S11TC"}
BALTIC_ROUTES_URL = ("https://www.balticexchange.com/content/dam/balticexchange/consumer/"
                     "documents/data-services/documentation/ocean-bulk-guides-policies/GMB.pdf")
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
    "europe": {"Antwerp", "Brunsbuettel", "Lisbon", "Rouen", "Rotterdam", "Teesport", "Ravenna"},
    "ecsa": {"Santos", "San Lorenzo", "Montevideo"},
    "us_gulf": {"New Orleans"},
    "us_gulf_ncsa": {"New Orleans", "Barranquilla", "Jose"},
    "med_black_sea": {"Arzew", "Batumi", "Constanta", "Damietta", "Mersa Al Brega", "Novorossiysk",
                      "Ravenna", "Trabzon", "Varna", "Yuzhnyy"},
    "sea": {"Bangkok", "Bontang", "Davao", "Hai Phong", "Kerteh"},
    "indonesia": {"Bontang"},
    "singapore_japan": {"Singapore", "Niihama", "Ningbo", "Qingdao", "Zhanjiang"},
    "north_asia": {"Qingdao", "Ulsan", "Niihama"},
    "north_china": {"Qingdao"},
    "shanghai_tokyo": {"Niihama", "Qingdao"},
    "china_korea": {"Ningbo", "Qingdao", "Ulsan", "Zhanjiang"},
    "south_china": {"Zhanjiang"},
    "east_india": {"Haldia"},
    "west_africa": {"Onne"},
    "south_africa": {"Richards Bay"},
}
# S2 covers a round voyage and is kept in the snapshot without a one-way match.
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
    "S10": ("indonesia", "south_china"),
    "S15": ("south_africa", "china_korea"),
}
BASKETS = {("Handysize", "Pacific"): "3TC", ("Handysize", "Atlantic"): "4TC",
           ("Supramax", "Pacific"): "3TC", ("Supramax", "Atlantic"): "3TC"}
PACIFIC = {"Indonesia", "Malaysia", "Vietnam", "Thailand", "Philippines", "Singapore",
           "China", "Japan", "South Korea", "Korea, Republic of", "Taiwan", "Brunei", "Australia"}
ATLANTIC = {"Colombia", "Venezuela", "Trinidad and Tobago", "United States", "Brazil", "Argentina",
            "Uruguay", "Morocco", "Portugal", "Belgium", "Germany", "Netherlands", "France",
            "United Kingdom", "Norway", "Finland", "Lithuania", "Poland", "Nigeria"}
REPORT_LIMIT = 12_000_000
MEDIA_URL = "https://fisapp.com/wp-json/wp/v2/media"
REPORT_URL = re.compile(r"https://fisapp\.com/wp-content/uploads/\d{4}/\d{2}/"
                        r"(Freight-Index-Report-(\d{4}-\d{2}-\d{2})(?:-\d+)?\.pdf)", re.I)
RUNTIME_REPORTS = "runtime/fis"
ROUTE_CODES = "|".join(code for routes in ROUTE_BENCHMARKS.values() for code in routes)
REQUIRED = set(CLASS_CODES.values()) | {f"{family} {region} {count}" for (family, region), count in BASKETS.items()}


def parse_report(path: Path):
    with path.open("rb") as file:
        raw = file.read(REPORT_LIMIT + 1)
    return parse_report_bytes(raw, path.name)


def parse_report_bytes(raw, source_file):
    if len(raw) > REPORT_LIMIT:
        raise ValueError("Laporan FIS terlalu besar.")
    reader = PdfReader(BytesIO(raw))
    series = {}
    observed = None
    for page_no, page in enumerate(reader.pages, 1):
        page_text = page.extract_text(extraction_mode="layout")
        date_match = re.search(r"\b([A-Za-z]{3}\s+\d{1,2},\s*20\d{2})\b", page_text)
        if observed is None and date_match:
            observed = datetime.strptime(" ".join(date_match[1].split()), "%b %d, %Y").date().isoformat()

        def add(code, label, amount):
            value = int(amount.replace(",", ""))
            if value <= 0 or code in series:
                raise ValueError(f"Nilai atau seri FIS tidak valid: {code}.")
            series[code] = {"value": str(value), "unit": "USD/day", "label": label, "page": page_no}

        for line in page_text.splitlines():
            summary = re.match(r"\s*(HS7TC|S11TC|S10TC)\s*\([^)]*\)\s+([\d,]+)\s", line)
            if summary:
                add(summary[1], summary[1], summary[2])
            regional = re.search(r"\b(Handysize|Supramax)\s+(Pacific|Atlantic)\s*([34]TC)\s+([\d,]+)\s", line)
            if regional:
                label = " ".join(regional.group(1, 2, 3))
                add(label, label, regional[4])

        # The layout view can move rate cells onto a separate line from their route code.
        for line in page.extract_text().splitlines():
            route = re.match(rf"\s*({ROUTE_CODES})(?:_63)?(?:\s*\([^)]*\))?\s+([\d,]+)\s+[+-]?[\d,.]+\s+[+-]?[\d,.]+%", line)
            if route:
                add(route[1], route[1], route[2])

    if not observed or not REQUIRED <= series.keys():
        raise ValueError("Tanggal atau seri utama FIS tidak lengkap. Periksa format laporan.")
    return {"provider": "FIS", "observed_on": observed, "ingested_at": datetime.now(timezone.utc).isoformat(),
            "source_file": source_file, "source_sha256": sha256(raw).hexdigest(), "series": series}


def save_report(snapshot, folder):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"tc-rates_{snapshot['observed_on']}.json"
    temporary = folder / f".{uuid4().hex}.tmp"
    try:
        temporary.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def latest_report(root):
    packaged = (root / "data/market_snapshots/fis").glob("tc-rates_*.json")
    runtime = (root / RUNTIME_REPORTS).glob("tc-rates_*.json")
    for path in sorted([*runtime, *packaged], key=lambda candidate: candidate.name, reverse=True):
        try:
            snapshot = json.loads(path.read_text(encoding="utf-8"))
            observed = datetime.fromisoformat(snapshot["observed_on"]).date().isoformat()
            datetime.fromisoformat(snapshot["ingested_at"])
            if (snapshot["provider"] == "FIS" and path.name == f"tc-rates_{observed}.json" and snapshot["source_file"]
                    and re.fullmatch(r"[a-f0-9]{64}", snapshot["source_sha256"])
                    and all(benchmark_quote(snapshot, code) for code in REQUIRED)):
                return snapshot
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def read_public(url, *, limit, content_type, params=None):
    with requests.get(url, params=params, timeout=(3, 6), allow_redirects=False, stream=True,
                      headers={"User-Agent": "PILOG Freight Desk/1.0", "Cache-Control": "no-cache"}) as response:
        response.raise_for_status()
        if response.status_code != 200 or content_type not in response.headers.get("Content-Type", ""):
            raise ValueError("Format respons FIS tidak valid.")
        content = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            content.extend(chunk)
            if len(content) > limit:
                raise ValueError("Respons FIS terlalu besar.")
    return bytes(content)


def refresh_report(root):
    """Discover public dated FIS reports and retain the newest verified snapshot."""
    cached = latest_report(root)
    try:
        media = json.loads(read_public(MEDIA_URL, limit=300_000, content_type="application/json",
                                       params={"search": "Freight Index Report", "per_page": 5,
                                               "orderby": "date", "order": "desc", "_fields": "source_url"}))
    except (OSError, ValueError):
        return cached
    if not isinstance(media, list):
        return cached
    candidates = {}
    for item in media:
        url = item.get("source_url") if isinstance(item, dict) else None
        match = REPORT_URL.fullmatch(url) if isinstance(url, str) else None
        if match and match[2] <= datetime.now(timezone.utc).date().isoformat():
            if cached and (match[2] < cached["observed_on"]
                           or (match[2] == cached["observed_on"] and url == cached.get("source_url"))):
                continue
            candidates[url] = (match[2], match[1])
    newest = sorted(candidates.items(), key=lambda item: item[1], reverse=True)[:2]
    for url, (observed, name) in newest:
        try:
            raw = read_public(url, limit=REPORT_LIMIT, content_type="application/pdf")
            snapshot = parse_report_bytes(raw, name)
            if snapshot["observed_on"] != observed:
                continue
        except (OSError, ValueError, PdfReadError, KeyError, TypeError):
            continue
        latest = latest_report(root)
        if latest and latest["observed_on"] > observed:
            return latest
        snapshot["source_url"] = url
        try:
            save_report(snapshot, root / RUNTIME_REPORTS)
        except OSError:
            pass
        return snapshot
    return cached


def benchmark_quote(snapshot, code):
    try:
        item = snapshot["series"][code]
        if (item["unit"] == "USD/day" and re.fullmatch(r"[1-9][0-9]*", str(item["value"]))
                and isinstance(item["page"], int) and item["page"] > 0):
            return item
    except (KeyError, TypeError):
        pass
    return None


def select_benchmark(snapshot, family, load, discharge):
    candidates = [code for code, (loading, discharging) in CARGO_ROUTE_AREAS.items()
                  if code in ROUTE_BENCHMARKS[family] and load.get("name") in PORT_AREAS[loading]
                  and discharge.get("name") in PORT_AREAS[discharging]]
    if len(candidates) == 1 and benchmark_quote(snapshot, candidates[0]):
        code = candidates[0]
        return code, "route_benchmark", "Pembanding rute muatan · " + ROUTE_BENCHMARKS[family][code]
    if candidates:
        reason = "Tarif kode rute tidak tersedia." if len(candidates) == 1 else "Ada lebih dari satu pembanding rute."
    else:
        reason = "Belum ada pembanding rute muatan yang cocok."
    for region, countries in (("Pacific", PACIFIC), ("Atlantic", ATLANTIC)):
        if load["country"] in countries and discharge["country"] in countries:
            regional = f"{family} {region} {BASKETS[(family, region)]}"
            if benchmark_quote(snapshot, regional):
                return regional, "regional_basket", f"{reason} Menggunakan basket {region}."
    return CLASS_CODES[family], "class_average", f"{reason} Menggunakan rata-rata kelas."
