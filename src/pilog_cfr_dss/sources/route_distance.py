"""Indicative sea distance between catalogued port coordinates."""
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import json
import re


@lru_cache(maxsize=8)
def _catalog(path: Path):
    raw = path.read_bytes()
    entries = {}
    for entry in json.loads(raw):
        key = (entry["name"].casefold(), entry["country"].casefold())
        coordinates = entry["coordinates"]
        if (key in entries or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}", entry["locode"])
                or len(coordinates) != 2 or not -180 <= coordinates[0] <= 180
                or not -90 <= coordinates[1] <= 90 or not entry["source"]):
            raise ValueError(f"INVALID_PORT_CATALOG:{entry['name']}")
        entries[key] = entry
    return entries, sha256(raw).hexdigest()


def port_catalog(root):
    entries, _ = _catalog(root / "data/catalogs/ports.json")
    return [(entry["name"], entry["country"]) for entry in entries.values()]


@lru_cache(maxsize=512)
def _sea_route(origin, destination):
    import searoute
    result = searoute.searoute(origin, destination, units='naut')
    value = Decimal(str(result.properties['length']))
    if not value.is_finite() or value <= 0:
        raise ValueError('INVALID_ROUTE_DISTANCE')
    return str(value)


def distance(origin, destination, *, catalog: Path):
    if origin == destination:
        raise ValueError("SAME_PORT")
    try:
        entries, digest = _catalog(catalog)
        first, second = (entries[tuple(value.casefold() for value in port)]
                         for port in (origin, destination))
        a, b = tuple(first["coordinates"]), tuple(second["coordinates"])
        return {"value": _sea_route(a, b), "unit": "NM", "loading_port": origin[0],
                "discharging_port": destination[0], "source_status": "estimated_sea_route",
                "source_reference": "Estimasi jarak laut", "provider": "Searoute",
                "origin_coordinates": a, "destination_coordinates": b,
                "origin_locode": first["locode"], "destination_locode": second["locode"],
                "origin_coordinate_source": first["source"],
                "destination_coordinate_source": second["source"],
                "port_catalog_sha256": digest, "origin_catalog_sha256": digest,
                "destination_catalog_sha256": digest, "coordinates_scope": "indicative_not_berth"}
    except (KeyError, OSError, ValueError) as error:
        raise ValueError("DISTANCE_UNAVAILABLE_ENTER_MANUALLY") from error
