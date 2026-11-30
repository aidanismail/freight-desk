"""Singapore VLSFO and LSMGO assessments from the public port price table."""
from datetime import date, datetime, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

import requests

URL = "https://shipandbunker.com/prices/apac/sea/sg-sin-singapore"
PROVIDER = "Ship & Bunker"
GRADES = ("VLSFO", "LSMGO")
MAX_PAGE_BYTES = 2_000_000
SINGAPORE = ZoneInfo("Asia/Singapore")


class PriceTables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.table = None
        self.row = None
        self.cell = None
        self.field = None

    def handle_starttag(self, tag, attrs):
        classes = dict(attrs).get("class", "").split()
        if tag == "table" and "port-prices" in classes:
            self.table = []
        elif self.table is not None:
            if tag == "tr":
                self.row = []
            elif tag in ("td", "th"):
                self.cell = {"text": "", "price-val": "", "rl-full": ""}
            elif tag == "span" and self.cell is not None and self.field is None:
                self.field = next((name for name in ("price-val", "rl-full") if name in classes), None)

    def handle_data(self, data):
        if self.cell is not None:
            self.cell["text"] += data
            if self.field:
                self.cell[self.field] += data

    def handle_endtag(self, tag):
        if tag == "span":
            self.field = None
        elif tag in ("td", "th") and self.cell is not None and self.row is not None:
            self.row.append(self.cell)
            self.cell = None
        elif tag == "tr" and self.row is not None and self.table is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table)
            self.table = None


MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
WEEKDAYS = "Mon Tue Wed Thu Fri Sat Sun".split()


def observation_date(label: str, today: date) -> date:
    match = re.fullmatch(r"(\w{3}),\s+(\w{3})\s+(\d{1,2})", label.strip())
    if not match:
        raise ValueError("Tanggal Ship & Bunker tidak dapat dibaca.")
    weekday, month, day = match.groups()
    month_day = (MONTHS.index(month) + 1, int(day))
    year = today.year - (month_day > (today.month, today.day))
    observed = date(year, *month_day)
    if WEEKDAYS[observed.weekday()] != weekday:
        raise ValueError("Tanggal Ship & Bunker tidak cocok dengan hari publikasi.")
    return observed


def parse_prices(html: str, fetched_at: datetime) -> dict:
    parser = PriceTables()
    parser.feed(html)
    parser.close()
    candidates = []
    for rows in parser.tables:
        if not rows:
            continue
        headers = [cell["text"].strip().upper() for cell in rows[0]]
        if not {"DATE", *GRADES}.issubset(headers):
            continue
        for row in rows[1:]:
            if len(row) != len(headers):
                continue
            label = row[headers.index("DATE")]["rl-full"]
            if not label:
                continue
            observed = observation_date(label, fetched_at.astimezone(SINGAPORE).date())
            candidates.append((observed, {grade: row[headers.index(grade)]["price-val"].strip()
                                         for grade in GRADES}))
    if not candidates:
        raise ValueError("Tabel harga VLSFO dan LSMGO Singapore belum tersedia.")
    observed, prices = max(candidates, key=lambda entry: entry[0])
    if any(day == observed and row != prices for day, row in candidates):
        raise ValueError("Terdapat lebih dari satu harga bunker untuk tanggal yang sama.")
    if not all(re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\.[0-9]{2}", value)
               and any(digit in value for digit in "123456789") for value in prices.values()):
        raise ValueError("Harga bunker Singapore terbaru tidak lengkap atau tidak valid.")
    return {
        "provider": PROVIDER,
        "url": URL,
        "fetched_at": fetched_at.isoformat(),
        "observed_on": observed.isoformat(),
        "prices": {grade: value.replace(",", "") for grade, value in prices.items()},
    }


def fetch_prices() -> dict:
    with requests.get(URL, headers={"User-Agent": "PILOG Freight Desk/1.0",
                                   "Accept": "text/html", "Cache-Control": "no-cache"},
                      timeout=(4, 8), stream=True) as response:
        response.raise_for_status()
        if "text/html" not in response.headers.get("Content-Type", ""):
            raise ValueError("Respons Ship & Bunker bukan halaman harga.")
        body = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            body.extend(chunk)
            if len(body) > MAX_PAGE_BYTES:
                raise ValueError("Halaman Ship & Bunker melebihi batas ukuran.")
    return parse_prices(body.decode("utf-8"), datetime.now(timezone.utc))


def save_prices(path: Path, snapshot: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(snapshot), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_prices(path: Path) -> dict | None:
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        fetched = datetime.fromisoformat(snapshot["fetched_at"])
        observed = date.fromisoformat(snapshot["observed_on"])
        if (snapshot["provider"] == PROVIDER and snapshot["url"] == URL and fetched.tzinfo
                and observed <= fetched.astimezone(SINGAPORE).date()
                and set(snapshot["prices"]) == set(GRADES)
                and all(re.fullmatch(r"[0-9]+\.[0-9]{2}", value)
                        and any(digit in value for digit in "123456789") for value in snapshot["prices"].values())):
            return snapshot
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None
