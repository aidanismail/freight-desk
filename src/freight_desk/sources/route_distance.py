"""Indicative sea distance between catalogued port coordinates."""
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import json
import re

from freight_desk.validation.numbers import number


def _valid_coordinates(point):
    return len(point) == 2 and -180 <= point[0] <= 180 and -90 <= point[1] <= 90


@lru_cache(maxsize=8)
def _catalog(path: Path):
    raw = path.read_bytes()
    return index_ports(json.loads(raw)), sha256(raw).hexdigest()


def index_ports(records):
    entries = {}
    for entry in records:
        key = (entry["name"].casefold(), entry["country"].casefold())
        connections = entry.get("sea_connections", ())
        locode = entry.get("locode")
        valid_identity = (re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}", locode) if locode is not None else
                          re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", entry.get("catalog_code", "")))
        if (key in entries or not valid_identity
                or not _valid_coordinates(entry["coordinates"]) or not entry["source"]
                or ("sea_anchor" in entry and not _valid_coordinates(entry["sea_anchor"]))
                or any(not path or not all(_valid_coordinates(point) for point in path) for path in connections)):
            raise ValueError(f"INVALID_PORT_CATALOG:{entry['name']}")
        number(entry.get("channel_nm", 0), "channel_nm", Decimal(0))
        entries[key] = entry
    return entries


def port_catalog(root, *, snapshot=None):
    entries, _ = snapshot if snapshot is not None else _catalog(root / "data/catalogs/ports.json")
    return [(entry["name"], entry["country"]) for entry in entries.values()]


@lru_cache(maxsize=512)
def _sea_route(origin, destination, connect_endpoints=False):
    import searoute
    if origin == destination:
        return Decimal(0)
    result = searoute.searoute(origin, destination, units='naut')
    value = Decimal(str(result.properties['length']))
    if not result.geometry.coordinates or not value.is_finite() or value < 0:
        raise ValueError('INVALID_ROUTE_DISTANCE')
    if connect_endpoints:
        from searoute.utils import distance_length

        value = Decimal(str(distance_length([origin, *result.geometry.coordinates, destination], units="naut")))
    return value


def _connections(entry):
    from searoute.utils import distance_length

    port = tuple(entry["coordinates"])
    channel = number(entry.get("channel_nm", 0), "channel_nm", Decimal(0))
    if "sea_anchor" in entry:
        yield tuple(entry["sea_anchor"]), channel
        return
    for connection in entry.get("sea_connections", ((),)):
        path = (port, *(tuple(point) for point in connection))
        approach = Decimal(str(distance_length(path, units="naut"))) if connection else Decimal(0)
        yield path[-1], approach + channel


def _route_basis(first, second):
    published = (first.get("published_distances", {}).get(second.get("locode"))
                 or second.get("published_distances", {}).get(first.get("locode")))
    if published:
        return {
            "value": str(number(published["value_nm"], "published distance", Decimal("0.01"))),
            "source_status": "published_sea_route",
            "source_reference": published["reference"],
            "provider": published["provider"],
        }
    connect_endpoints = any(key in entry for entry in (first, second)
                            for key in ("province", "catalog_code", "source_provider"))
    value, from_anchor, to_anchor, from_approach, to_approach = min(
        (_sea_route(start, end, connect_endpoints) + outbound + inbound, start, end, outbound, inbound)
        for start, outbound in _connections(first) for end, inbound in _connections(second)
    )
    if value <= 0:
        raise ValueError("INVALID_ROUTE_DISTANCE")
    if connect_endpoints:
        from searoute.utils import distance_length

        straight = Decimal(str(distance_length([first["coordinates"], second["coordinates"]], units="naut")))
        if value < straight * Decimal("0.99"):
            raise ValueError("INVALID_ROUTE_DISTANCE")
    basis = {"value": str(value), "source_status": "estimated_sea_route",
             "source_reference": "Estimasi jarak laut", "provider": "Searoute"}
    if connect_endpoints:
        basis["source_reference"] = "Estimasi jarak laut termasuk sambungan ke jaringan Searoute"
    if from_approach or to_approach:
        basis.update(origin_network_anchor=from_anchor, destination_network_anchor=to_anchor,
                     origin_approach_nm=str(from_approach), destination_approach_nm=str(to_approach))
    return basis


def distance(origin, destination, *, catalog: Path, snapshot=None):
    if origin == destination:
        raise ValueError("SAME_PORT")
    try:
        entries, digest = snapshot if snapshot is not None else _catalog(catalog)
        first, second = (entries[tuple(value.casefold() for value in port)]
                         for port in (origin, destination))
        a, b = tuple(first["coordinates"]), tuple(second["coordinates"])
        sources = {
            f"{side}_coordinate_{field}": entry["source_" + field]
            for side, entry in (("origin", first), ("destination", second))
            for field in ("provider", "observed_on", "edition")
            if entry.get("source_" + field)
        }
        identifiers = {
            f"{side}_{field}": entry[field]
            for side, entry in (("origin", first), ("destination", second))
            for field in ("locode", "catalog_code", "djpl_code")
            if entry.get(field)
        }
        return {**_route_basis(first, second), "unit": "NM", "loading_port": origin[0],
                "discharging_port": destination[0],
                "origin_coordinates": a, "destination_coordinates": b,
                **identifiers,
                "origin_coordinate_source": first["source"],
                "destination_coordinate_source": second["source"], **sources,
                "port_catalog_sha256": digest, "origin_catalog_sha256": digest,
                "destination_catalog_sha256": digest, "coordinates_scope": "indicative_not_berth"}
    except (KeyError, OSError, ValueError) as error:
        raise ValueError("DISTANCE_UNAVAILABLE_ENTER_MANUALLY") from error
