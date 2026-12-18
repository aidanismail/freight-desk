"""Publish one reviewed dataset atomically using a database writer connection."""
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from freight_desk.catalogs import CALCULATION_DOCUMENTS
from freight_desk.catalogs.records import Batch, Commodity, Port, Source, Vessel, require_unique_codes
from freight_desk.models.freight_desk import AMMONIA, COMMODITIES, GAS_DENSITY_MT_M3
from freight_desk.sources.route_distance import index_ports
from freight_desk.validation.numbers import unique_object


MODELS = {"ports": Port, "commodities": Commodity, "vessels": Vessel}


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def upsert(connection, table, keys, fields, *, keep_existing=()):
    columns = list(fields)
    updates = [
        sql.SQL("{column} = {value}").format(
            column=sql.Identifier(column),
            value=(sql.SQL("COALESCE(EXCLUDED.{0}, existing.{0})").format(sql.Identifier(column))
                   if column in keep_existing else sql.SQL("EXCLUDED.{}").format(sql.Identifier(column))),
        )
        for column in columns if column not in keys
    ]
    statement = sql.SQL("""INSERT INTO freight_catalog.{table} AS existing ({columns}) VALUES ({values})
        ON CONFLICT ({keys}) DO UPDATE SET {updates} RETURNING id""").format(
        table=sql.Identifier(table), columns=sql.SQL(", ").join(map(sql.Identifier, columns)),
        values=sql.SQL(", ").join(sql.Placeholder() for _ in columns),
        keys=sql.SQL(", ").join(map(sql.Identifier, keys)), updates=sql.SQL(", ").join(updates),
    )
    return connection.execute(statement, list(fields.values())).fetchone()[0]


def publish_port(connection, record, import_digest, source, *, routing=None):
    if record.enable_routing and routing is None:
        routing = {"name": record.name, "country": record.country, "locode": record.locode,
                   "coordinates": [float(record.longitude), float(record.latitude)], "source": source.reference,
                   "source_provider": source.provider, "source_edition": source.edition,
                   "source_observed_on": source.observed_on.isoformat() if source.observed_on else None}
        if record.locode is None:
            routing["catalog_code"] = record.code
            if record.djpl_code:
                routing["djpl_code"] = record.djpl_code
        index_ports([routing])
    # A registry update can enrich a seeded port without replacing its approved routing data.
    prior = connection.execute("SELECT routing FROM freight_catalog.ports WHERE code = %s", (record.code,)).fetchone()
    if prior and prior[0]:
        original = prior[0]
        if (record.name, record.country, record.locode) != (original["name"], original["country"], original["locode"]):
            raise ValueError(f"Port {record.code} conflicts with its approved route identity.")
        if routing is not None and routing != original:
            raise ValueError(f"Port {record.code} already has approved routing. Review the route change separately.")
    data = record.model_dump(exclude={"terminals", "enable_routing"})
    port_id = upsert(connection, "ports", ("code",),
                     {**data, "routing": Jsonb(routing) if routing is not None else None, "import_digest": import_digest},
                     keep_existing=("routing",))
    for item in record.terminals:
        terminal_id = upsert(connection, "terminals", ("port_id", "code"),
                             {**item.model_dump(exclude={"berths"}), "port_id": port_id, "import_digest": import_digest})
        for berth in item.berths:
            upsert(connection, "berths", ("terminal_id", "code"),
                   {**berth.model_dump(), "terminal_id": terminal_id, "import_digest": import_digest})


def publish_record(connection, dataset, record, import_digest, source):
    if dataset == "ports":
        publish_port(connection, record, import_digest, source)
    elif dataset == "commodities":
        estimator = connection.execute(
            "SELECT estimator_key, kind FROM freight_catalog.commodities WHERE code = %s", (record.code,)
        ).fetchone()
        if estimator and estimator[0] and record.kind != estimator[1]:
            raise ValueError(f"Commodity {record.code} conflicts with its approved estimator type.")
        upsert(connection, dataset, ("code",), {**record.model_dump(), "import_digest": import_digest})
    else:
        previous = connection.execute(
            "SELECT imo, registration_authority, registration_number, mmsi FROM freight_catalog.vessels WHERE code = %s",
            (record.code,),
        ).fetchone()
        if previous:
            identifiers = (record.imo, record.registration_authority, record.registration_number)
            if (any(old and old != new for old, new in zip(previous[:3], identifiers))
                    or (not any(previous[:3]) and previous[3] and previous[3] != record.mmsi)):
                raise ValueError(f"Vessel {record.code} has conflicting registry identifiers.")
        upsert(connection, dataset, ("code",), {**record.model_dump(), "import_digest": import_digest})


def record_import(connection, import_digest, source):
    # Imports are serialized so that identity checks and upserts see a consistent catalog.
    connection.execute("SELECT pg_advisory_xact_lock(hashtext('freight-desk-catalog-import'))")
    return connection.execute("""
        INSERT INTO freight_catalog.imports (digest, provider, reference, observed_on, edition)
        VALUES (%s, %s, %s, %s, %s) ON CONFLICT (digest) DO NOTHING
        """, (import_digest, source.provider, source.reference, source.observed_on, source.edition)).rowcount == 1


def import_file(url, path, *, publish=False):
    if path.stat().st_size > 10_000_000:
        raise ValueError("The normalized import file exceeds 10 MB.")
    data = json.loads(path.read_text(encoding="utf-8-sig"), parse_float=Decimal, object_pairs_hook=unique_object)
    batch = Batch.model_validate(data)
    records = [MODELS[batch.dataset].model_validate(item) for item in batch.records]
    require_unique_codes(records)
    if batch.dataset == "vessels" and batch.vessel_origin == "external_registry" and any(
        record.kind in ("Tug", "Barge") for record in records
    ):
        raise ValueError("External registry imports accept Handysize, Supramax, SR, and Handy SR. "
                         "Use a reviewed local-curated file for Indonesian tugs and barges.")
    normalized = batch.model_dump(mode="json", exclude={"records"})
    normalized["records"] = [record.model_dump(mode="json") for record in sorted(records, key=lambda item: item.code)]
    import_digest = fingerprint(normalized)
    with psycopg.connect(url, connect_timeout=3) as connection:
        if not record_import(connection, import_digest, batch.source):
            return {"status": "already_published", "dataset": batch.dataset, "records": len(records)}
        for record in records:
            publish_record(connection, batch.dataset, record, import_digest, batch.source)
        if not publish:
            connection.rollback()
    return {"status": "published" if publish else "preview", "dataset": batch.dataset, "records": len(records)}


def initialize(url, root):
    folder = root / "data/catalogs"
    documents = {key: json.loads((folder / (key + ".json")).read_text(encoding="utf-8")) for key in CALCULATION_DOCUMENTS}
    ports = json.loads((folder / "ports.json").read_text(encoding="utf-8"))
    index_ports(ports)
    voyage = documents["voyage-defaults"]["voyages"][0]["fields"]
    default_ports = {}
    for field in ("loading_port", "discharging_port"):
        name = voyage[field]
        matches = [port for port in ports if port["name"].casefold() == name.casefold()]
        if len(matches) != 1:
            raise ValueError(f"Seed voyage port {name} is missing or ambiguous.")
        default_ports[name] = matches[0]["country"]
    documents["default-route-ports"] = default_ports
    import_digest = fingerprint({"ports": ports, "commodities": COMMODITIES, "documents": documents})
    source = Source(provider="Freight Desk", reference="data/catalogs and models/freight_desk.py",
                    edition="seed-" + import_digest[:12])
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    with psycopg.connect(url, connect_timeout=3) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('freight-desk-catalog-schema'))")
        connection.execute(schema)
        if not record_import(connection, import_digest, source):
            return {"status": "already_initialized"}
        for key, value in documents.items():
            connection.execute("""
                INSERT INTO freight_catalog.calculation_documents (name, payload, import_digest)
                VALUES (%s, %s, %s) ON CONFLICT (name) DO NOTHING
                """, (key, Jsonb(value), import_digest))
        for entry in ports:
            if connection.execute("SELECT 1 FROM freight_catalog.ports WHERE code = %s", (entry["locode"],)).fetchone():
                continue
            lon, lat = entry["coordinates"]
            record = Port(code=entry["locode"], locode=entry["locode"], name=entry["name"],
                          country=entry["country"], longitude=lon, latitude=lat)
            publish_port(connection, record, import_digest, source, routing=entry)
        for key, name in COMMODITIES.items():
            if connection.execute("SELECT 1 FROM freight_catalog.commodities WHERE code = %s", (key,)).fetchone():
                continue
            gas = key == AMMONIA
            record = Commodity(code=key, name=name, kind="liquid_bulk" if gas else "dry_bulk",
                               density_mt_m3=GAS_DENSITY_MT_M3 if gas else None,
                               density_basis="Freight Desk FD.5 planning assumption" if gas else None)
            upsert(connection, "commodities", ("code",), {**record.model_dump(), "estimator_key": key,
                                                         "import_digest": import_digest})
    return {"status": "initialized", "ports": len(ports), "commodities": len(COMMODITIES)}
