"""Product-specific, hash-cached table extraction from supplied Nitrogen PDFs."""
from copy import deepcopy
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import json
import re
import pypdfium2 as pdfium
from freight_desk.models.freight_desk import AMMONIA, COMMODITIES
from freight_desk.validation.numbers import number

PARSER_VERSION = "NITROGEN.1"
NUMBER = r"\d+(?:\.\d+)?"


def _pages(path):
    doc = pdfium.PdfDocument(str(path))
    pages = []
    try:
        for i in (0, 1):
            page = doc[i]
            text = page.get_textpage()
            try:
                pages.append("\n".join(x.strip() for x in text.get_text_range().splitlines() if x.strip()))
            finally:
                text.close()
                page.close()
    finally:
        doc.close()
    return pages


def _record(path, digest, publisher, date, product, label, low, high, page, basis, kind="commodity", **extra):
    if number(low) <= 0 or number(high) < number(low):
        raise ValueError("INVALID_ASSESSMENT_RANGE")
    return dict(product=product, publisher=publisher, label=label, low=low, high=high,
                basis=basis, unit="USD/MT", observation_date=date, page=page,
                source_file=path.name, source_reference=f"data/sources/market/{publisher.lower()}/" + path.name,
                source_sha256=digest, evidence="table", kind=kind,
                parser_version=PARSER_VERSION, **extra)


@lru_cache(maxsize=16)
def _read(filename, digest):
    path = Path(filename)
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("REPORT_CHANGED_DURING_READ")
    first, second = _pages(path)
    out = []
    if path.name.lower().startswith("argus"):
        match = re.search(r"Issue\s+\S+\s*\|\s*\w+\s+(\d{1,2}\s+\w+\s+\d{4})", first)
        if not match:
            raise ValueError("ARGUS_DATE_NOT_FOUND")
        date = datetime.strptime(match[1], "%d %B %Y").date().isoformat()
        sections = [
            ("urea_granular", "Granular urea - fob bulk", "Sustainable Nitrogen prices", "granular"),
            ("ammonium_sulphate", "Ammonium sulphate – bulk", "Ammonium chloride - bulk", "as_labelled"),
            ("ammonium_chloride", "Ammonium chloride - bulk", "Ammonium nitrate", "bulk"),
        ]
        for product, start, end, grade in sections:
            if start not in second or end not in second.split(start, 1)[1]:
                raise ValueError("ARGUS_SECTION_MISSING:" + product)
            section = second.split(start, 1)[1].split(end, 1)[0]
            for line in section.splitlines():
                m = re.match(r"^(.+?)\s+(" + NUMBER + r")\s*[-–]\s*(" + NUMBER + r")(?:\s|$)", line)
                if not m:
                    continue
                label, lo, hi = m.groups()
                if any(x in label for x in ("$/st", "A$/t", "€/t", "£/t", "weighted average")):
                    continue
                basis = "CFR" if re.search(r"\bcfr\b", label, re.I) else "FCA" if "fca" in label.lower() else "FOB"
                out.append(_record(path, digest, "Argus", date, product, label, lo, hi, 2, basis, grade=grade))
        freight = second.split("Urea freight", 1)[1].split("UAN solution", 1)[0]
        for line in freight.splitlines():
            m = re.match(r"^(.+?)\s+(\d+)\s+(" + NUMBER + r")\s+(" + NUMBER + r")$", line)
            if m:
                # Keep source route label intact; do not infer exact ports.
                out.append(_record(path, digest, "Argus", date, "urea_granular", m[1],
                    m[3], m[4], 2, "Freight", "freight", cargo_kt=m[2], grade="urea"))
    else:
        match = re.search(r"Volume\s+\d+\s*/\s*Issue\s+\d+\s*/\s*(\w+\s+\d{1,2},\s*\d{4})", first)
        if not match:
            raise ValueError("FERTECON_DATE_NOT_FOUND")
        date = datetime.strptime(match[1], "%B %d, %Y").date().isoformat()
        for page, text in enumerate((first, second), 1):
            for line in text.splitlines():
                m = re.match(r"^(.+?)\s+([A-Z0-9]{6,10})\s+(\S+)\s+(\S+)", line)
                if not m:
                    continue
                label, symbol, close, spread = m.groups()
                if "urea" in label.lower() and "(granular)" in label.lower() and "automotive" not in label.lower():
                    product, grade = "urea_granular", "granular"
                elif "ammonium sulfate" in label.lower():
                    product, grade = "ammonium_sulphate", "compacted" if "compact" in label.lower() else "caprolactam"
                else:
                    continue
                if any(x in label for x in ("$/st", "Eur/mt", "Yuan/mt", "GBP/mt")):
                    continue
                values = re.fullmatch("(" + NUMBER + r")[-–](" + NUMBER + ")", spread)
                if values:
                    low, high = values.groups()
                elif re.fullmatch(NUMBER, close) and spread in ("–", "-"):
                    low = high = close
                else:
                    continue
                basis = label.split()[0]
                if basis not in ("FOB", "CFR", "FCA", "CIF"):
                    continue
                out.append(_record(path, digest, "Fertecon", date, product, label,
                                   low, high, page, basis, symbol=symbol, grade=grade))
        freight = second.split("Platts Fertecon dry bulk fertilizer freight assessments", 1)[1].split("Nitrates", 1)[0]
        for line in freight.splitlines():
            m = re.match(r"^(.+?)\s+\((\d+)kt\)\s+(\w+)\s+\S+\s+(" + NUMBER + r")[-–](" + NUMBER + ")", line)
            if m:
                out.append(_record(path, digest, "Fertecon", date, "dry_bulk_fertilizer",
                    m[1], m[4], m[5], 2, "Freight", "freight", cargo_kt=m[2], symbol=m[3], grade="not_stated"))
            else:
                point = re.match(r"^(.+?)\s+\((\d+)kt\)\s+(\w+)\s+(" + NUMBER + r")\s+[-–](?:\s|$)", line)
                if point:
                    out.append(_record(path, digest, "Fertecon", date, "dry_bulk_fertilizer",
                        point[1], point[4], point[4], 2, "Freight", "freight",
                        cargo_kt=point[2], symbol=point[3], grade="not_stated"))
    return out


def read_ammonia(path):
    digest = sha256(path.read_bytes()).hexdigest()
    first, second = _pages(path)
    out = []
    if path.name.startswith("Argus"):
        edition = re.search(r"Issue\s+\S+\s*\|\s*\w+\s+(\d{1,2}\s+\w+\s+\d{4})", first)
        if not edition:
            raise ValueError("ARGUS_AMMONIA_DATE_NOT_FOUND")
        issued = datetime.strptime(edition[1], "%d %B %Y").date()
        price_text = second.split("Ammonia weekly prices", 1)[1].split("JKLAB", 1)[0]
        price_text = re.sub(r"(East Asia \(excl Taiwan\))\s*\n(contract )", r"\1 \2", price_text)
        basis = None
        for line in price_text.splitlines():
            if line.upper() in {"FOB", "CFR"}:
                basis = line.upper()
            match = re.fullmatch(rf"(.+?)\s+({NUMBER})-({NUMBER})\s+.+", line)
            if match and basis and not any(term in match[1] for term in ("$/st", "Yn/t")):
                out.append(_record(path, digest, "Argus", issued.isoformat(), AMMONIA, match[1],
                                   match[2], match[3], 2, basis))
        freight_text = second.split("Ammonia weekly freight rates", 1)[1].split("Full range", 1)[0]
        header = re.search(r"Route Volume (\d{1,2} [A-Za-z]{3}) (\d{1,2} [A-Za-z]{3}) Week", freight_text)
        if not header:
            raise ValueError("ARGUS_AMMONIA_FREIGHT_DATE_NOT_FOUND")
        observed = datetime.strptime(f"{header[2]} {issued.year}", "%d %b %Y").date()
        if observed > issued:
            observed = observed.replace(year=issued.year - 1)
        # Two destinations can wrap onto a second line in the PDF text layer.
        freight_text = re.sub(r"(?<=\+)\n|(?<=\+Point)\n", " ", freight_text)
        for line in freight_text.splitlines():
            match = re.fullmatch(rf"(.+? to .+?)\s+(\d+)\s+{NUMBER}\s+({NUMBER})\s+[-+]?{NUMBER}", line)
            if match:
                out.append(_record(path, digest, "Argus", observed.isoformat(), AMMONIA, match[1],
                                   match[3], match[3], 2, "Freight", "freight", cargo_mt=match[2]))
    else:
        edition = re.search(r"Volume\s+\d+\s*/\s*Issue\s+\d+\s*/\s*(\w+\s+\d{1,2},\s*\d{4})", first)
        if not edition:
            raise ValueError("FERTECON_AMMONIA_DATE_NOT_FOUND")
        observed = datetime.strptime(edition[1], "%B %d, %Y").date().isoformat()
        price_text, freight_text = first.split("Platts Fertecon freight routes", 1)
        for line in price_text.splitlines():
            match = re.match(r"^(FOB|CFR) (.+?)\s+([A-Z0-9]{6,10})\s+(\S+)\s+(\S+)", line)
            if not match:
                continue
            basis, label, symbol, close, spread = match.groups()
            values = re.fullmatch(rf"({NUMBER})[-–]({NUMBER})", spread)
            if values:
                low, high = values.groups()
            elif re.fullmatch(NUMBER, close) and spread in ("–", "-"):
                low = high = close
            else:
                continue
            out.append(_record(path, digest, "Fertecon", observed, AMMONIA, label,
                               low, high, 1, basis, symbol=symbol))
        for line in freight_text.splitlines():
            match = re.match(rf"^Ammonia Freight (.+?) (\d+)kt (\w+) ({NUMBER})-({NUMBER})\b", line)
            if match:
                label, kt, symbol, low, high = match.groups()
                out.append(_record(path, digest, "Fertecon", observed, AMMONIA, label,
                                   low, high, 1, "Freight", "freight", cargo_kt=kt, symbol=symbol))
    if not out:
        raise ValueError("NO_AMMONIA_ASSESSMENTS")
    return [dict(row, parser_version="AMMONIA.1", source_reference=row["source_file"]) for row in out]


@lru_cache(maxsize=8)
def ammonia_snapshot(path):
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return []


def read_assessments(root, *, scope=None):
    """Latest parseable edition per publisher; failures remain explicit."""
    records, errors = [], []
    for prefix in (() if scope == "gas" else ("Argus", "Fertecon")):
        candidates = []
        for path in (Path(root) / "data/sources/market" / prefix.lower()).glob(prefix + "*Nitrogen*.pdf"):
            try:
                items = _read(str(path.resolve()), sha256(path.read_bytes()).hexdigest())
                if not items:
                    raise ValueError("NO_ASSESSMENTS")
                candidates.append(items)
            except (ValueError, OSError, pdfium.PdfiumError, IndexError) as error:
                errors.append({"source": path.name, "error": str(error)})
        if candidates:
            date = max(items[0]["observation_date"] for items in candidates)
            latest = [items for items in candidates if items[0]["observation_date"] == date]
            if len({items[0]["source_sha256"] for items in latest}) != 1:
                errors.append({"source": prefix, "error": "AMBIGUOUS_LATEST_EDITION"})
            else:
                records.extend(latest[0])
    if scope != "dry":
        records.extend(ammonia_snapshot(Path(root) / "data/market_snapshots/fertilizer/ammonia.json"))
    return {"parser_version": PARSER_VERSION, "records": deepcopy(records), "errors": errors}


def for_product(snapshot, product):
    if product not in COMMODITIES:
        raise ValueError("UNSUPPORTED_COMMODITY")
    return [deepcopy(r) for r in snapshot["records"] if r["kind"] == "commodity" and r["product"] == product]


REGION_COUNTRIES = {
    "Southeast Asia": ("Indonesia", "Malaysia", "Singapore", "Brunei", "Vietnam", "Thailand", "Philippines"),
    "East Asia": ("China", "South Korea", "Japan", "Taiwan"),
    "South Asia": ("India", "Bangladesh"),
    "North Africa": ("Algeria", "Egypt", "Libya", "Morocco", "Tunisia"),
    "Middle East": ("Jordan", "Oman", "Qatar", "Saudi Arabia"),
    "Northwest Europe": ("Belgium", "France", "Germany", "Netherlands", "United Kingdom"),
    "Baltic": ("Finland", "Lithuania", "Poland"),
    "Black Sea": ("Bulgaria", "Georgia", "Romania", "Ukraine", "Russia"),
    "South America East Coast": ("Argentina", "Brazil", "Uruguay"),
    "Caribbean": ("Trinidad and Tobago", "Colombia", "Venezuela"),
    "Mediterranean": ("Algeria", "Egypt", "Libya", "Morocco", "Turkey", "Italy"),
    "Southern Africa": ("South Africa",),
    "West Africa": ("Nigeria",),
}
COUNTRY_REGION = {country: region for region, countries in reversed(tuple(REGION_COUNTRIES.items())) for country in countries}
PORT_AREAS = {
    ("Mundra", "India"): "West Coast India",
    ("Haldia", "India"): "East Coast India",
    ("Kakinada", "India"): "East Coast India",
    ("Paradip", "India"): "East Coast India",
    ("Kandla", "India"): "West Coast India",
    ("Tuticorin", "India"): "East Coast India",
    ("Lazaro Cardenas", "Mexico"): "WC Mexico",
    ("New Orleans", "United States"): "US Gulf",
    ("Donaldsonville", "United States"): "US Gulf",
    ("Houston", "United States"): "US Gulf",
    ("Tampa", "United States"): "US Gulf",
    ("Texas City", "United States"): "US Gulf",
    ("Point Comfort", "United States"): "US Gulf",
}
AREA_ALIASES = {
    "se asia": "Southeast Asia",
    "nw europe": "Northwest Europe",
    "far east asia": "East Asia",
    "far east": "East Asia",
    "med region": "Mediterranean",
    "mideast gulf": "Middle East",
    "middle east gulf": "Middle East",
    "french bay": "France",
    "gresik": "Indonesia",
    "vancouver": "Canada",
    "china river": "China",
    "china east": "China",
    "south china": "China",
    "nola": "US Gulf",
    "usg": "US Gulf",
    "korea": "South Korea",
}
COAST_COUNTRY = {
    "West Coast India": "India", "East Coast India": "India",
    "WC Mexico": "Mexico", "EC Mexico": "Mexico", "US Gulf": "United States",
}
AREA_ALIASES.update({name.casefold(): name for name in (
    *COUNTRY_REGION, *REGION_COUNTRIES, *COAST_COUNTRY, "Australia", "Canada", "Chile",
    "Colombia", "Italy", "Mexico", "Norway", "Portugal", "Southeast Africa", "Turkey",
    "Trinidad and Tobago", "United States", "Venezuela",
)})


EXACT_PORT_COUNTRIES = {
    "Antwerp": "Belgium", "Arzew": "Algeria", "Bontang": "Indonesia", "Caojing": "China",
    "Jorf Lasfar": "Morocco", "Luwuk": "Indonesia", "Niihama": "Japan",
    "Point Lisas": "Trinidad and Tobago", "Ras Al Khair": "Saudi Arabia",
    "Richards Bay": "South Africa", "Rotterdam": "Netherlands", "Taichung": "Taiwan",
    "Tees": "United Kingdom", "Ulsan": "South Korea",
    **{port: country for port, country in PORT_AREAS},
}
PORT_ALIASES = {"ras al-khair": "Ras Al Khair", "tees": "Teesport"}


def area_match(assessment, port):
    country = port["country"]
    coast = PORT_AREAS.get((port.get("name"), country))
    if assessment in COAST_COUNTRY:
        if coast:
            return 4 if assessment == coast else 0
        return 1 if COAST_COUNTRY[assessment] == country else 0
    if assessment == country:
        return 3
    if country in REGION_COUNTRIES.get(assessment, ()):
        return 2
    region = COUNTRY_REGION.get(country)
    if region is not None and assessment == region:
        return 2
    return int(region is not None and COUNTRY_REGION.get(assessment) == region)


def destination_context(snapshot, product, destination):
    """Select a short list for the destination, preferring CFR across publishers."""
    loc = destination if isinstance(destination, dict) else {"country": destination}
    rows = []
    for record in for_product(snapshot, product):
        # Match country/region names, including aliases, as whole terms.
        label = record["label"].casefold()
        if loc["country"] == "Taiwan" and re.search(r"\bexc(?:l)? taiwan\b", label):
            continue
        rank = max((area_match(area, loc) for alias, area in AREA_ALIASES.items()
                    if re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", label)), default=0)
        if rank:
            rows.append((record, rank))
    cfr = [pair for pair in rows if pair[0]["basis"] == "CFR"]
    ranked = sorted(cfr or rows, key=lambda pair: pair[0]["observation_date"], reverse=True)
    ranked.sort(key=lambda pair: -pair[1])
    if product == AMMONIA and ranked:
        # Show both publishers when their geographic scope ties.
        highest_score = ranked[0][1]
        first_by_source = {}
        for record, score in ranked:
            if score == highest_score:
                first_by_source.setdefault(record["publisher"], record)
        distinct = list(first_by_source.values())
        return (distinct + [record for record, _ in ranked if record not in distinct])[:3]
    return [record for record, _ in ranked[:3]]


def freight_route(label):
    parts = re.split(r"\s+[–—-]\s+", label.strip(), maxsplit=1)
    if len(parts) == 2:
        return tuple(part.strip(" ,") for part in parts)
    # Argus puts loading and destination in adjacent columns without a separator.
    for origin in sorted(AREA_ALIASES, key=len, reverse=True):
        if label.casefold().startswith(origin + " "):
            return label[:len(origin)], label[len(origin):].strip()
    return None


def ammonia_route(label):
    if " to " in label:
        return tuple(label.split(" to ", 1))
    parts = re.split(r"-(?=[A-Z])", label, maxsplit=1)
    return tuple(parts) if len(parts) == 2 else None


def ammonia_match(label, port):
    # Parentheses can narrow a coast/country or merely flag multi-port/route via.
    label = label.strip()
    coast_label = {"W. Coast": "West Coast India", "E. Coast": "East Coast India"}
    if label.startswith("India"):
        return max((area_match(area, port) for coast, area in coast_label.items() if coast in label),
                   default=area_match("India", port))
    if label.startswith("Far East Asia ("):
        country = re.fullmatch(r"Far East Asia \((Taiwan|South Korea)\)", label)
        if country:
            return area_match(country[1], port)
    names = re.sub(r"\s*\([^)]*\)", "", label).split("+")
    ranks = []
    for reported in names:
        selected = reported.strip()
        actual = PORT_ALIASES.get(selected.casefold(), selected)
        country = EXACT_PORT_COUNTRIES.get(selected) or EXACT_PORT_COUNTRIES.get(actual)
        if country == port["country"] and actual == port.get("name"):
            ranks.append(5 if len(names) == 1 else 4)
        else:
            area = AREA_ALIASES.get(selected.casefold(), country)
            ranks.append(area_match(area, port) if area else 0)
    return max(ranks, default=0)


def nearby_freight(snapshot, product, ports, cargo):
    """Rank directional dry-bulk evidence by geography, then nominal parcel size."""
    try:
        cargo = number(cargo, "muatan nominal")
    except ValueError:
        return []
    if cargo <= 0:
        return []
    ranked = []
    gas = product == AMMONIA
    eligible = (AMMONIA,) if gas else (product, "dry_bulk_fertilizer")
    for item in snapshot["records"]:
        if item["kind"] != "freight" or item["product"] not in eligible:
            continue
        route = ammonia_route(item["label"]) if gas else freight_route(item["label"])
        if not route:
            continue
        if gas:
            from_rank = ammonia_match(route[0], ports["load"])
            to_rank = ammonia_match(route[1], ports["discharge"])
        else:
            origin, destination = (AREA_ALIASES.get(end.casefold()) for end in route)
            if origin is None or destination is None:
                continue
            from_rank = area_match(origin, ports["load"])
            to_rank = area_match(destination, ports["discharge"])
        if not to_rank:
            continue
        if item.get("cargo_mt") is not None:
            cargo_mt = number(item["cargo_mt"], "tonnage assessment")
        elif item.get("cargo_kt") is not None:
            cargo_mt = number(item["cargo_kt"], "tonnage assessment") * 1000
        else:
            continue
        if cargo_mt <= 0:
            continue
        scope = "route" if from_rank else "destination"
        row = dict(item, label=" → ".join(route), cargo_mt=cargo_mt, route_scope=scope)
        priority = (-min(from_rank, to_rank), -to_rank, -from_rank, abs(cargo_mt - cargo),
                    item["product"] != product)
        ranked.append((priority, row))
    ranked.sort(key=lambda pair: pair[1]["observation_date"], reverse=True)
    ranked.sort(key=lambda pair: pair[0])
    matched = [row for _, row in ranked if row["route_scope"] == "route"]
    return matched[:3] if matched else [row for _, row in ranked[:2]]


def market_context(case):
    product = case["commodity"]
    if product not in COMMODITIES:
        return {"route_filtered": True, "prices": [], "voyages": []}
    snapshot = case["report_snapshot"]
    ports = case["ports"]
    def label_product(rows):
        return [dict(row, product_label=COMMODITIES.get(row["product"], "Pupuk curah kering")) for row in rows]

    return {"route_filtered": True,
            "prices": label_product(destination_context(snapshot, product, ports["discharge"])),
            "voyages": label_product(nearby_freight(snapshot, product, ports, case["cargo_mt"]))}
