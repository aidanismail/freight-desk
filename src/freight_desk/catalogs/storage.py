"""Read-only database access for the API and versioned catalog inputs."""
from contextlib import contextmanager
from hashlib import sha256
import json

import psycopg
from psycopg import sql
from psycopg.errors import InsufficientPrivilege, InvalidSchemaName, QueryCanceled, UndefinedTable
from psycopg.rows import dict_row

from freight_desk.catalogs import CALCULATION_DOCUMENTS
from freight_desk.sources.route_distance import index_ports


class CatalogUnavailable(Exception):
    """The configured catalog database or its required seed is unavailable."""


def catalog_document(root, name, *, catalogs=None):
    if catalogs is not None:
        return catalogs.document(name)
    return json.loads((root / "data/catalogs" / (name + ".json")).read_text(encoding="utf-8"))


SEARCH_FIELDS = {
    "ports": sql.SQL("concat_ws(' ', c.name, c.code, c.country, c.locode, c.djpl_code, array_to_string(c.aliases, ' '))"),
    "commodities": sql.SQL("concat_ws(' ', c.name, c.code, c.kind, c.grade, c.imsbc_name, array_to_string(c.aliases, ' '))"),
    "vessels": sql.SQL("concat_ws(' ', c.name, c.code, c.kind, c.imo, c.mmsi, c.registration_number, array_to_string(c.aliases, ' '))"),
}

TERMINALS = sql.SQL("""
    , (SELECT jsonb_agg(jsonb_build_object(
            'id', t.id, 'code', t.code, 'name', t.name,
            'source', jsonb_build_object('provider', ts.provider, 'reference', ts.reference,
                'observed_on', ts.observed_on, 'edition', ts.edition),
            'berths', COALESCE((SELECT jsonb_agg(jsonb_build_object(
                'id', b.id, 'code', b.code, 'name', b.name, 'max_draft_m', b.max_draft_m::text,
                'source', jsonb_build_object('provider', bs.provider, 'reference', bs.reference,
                    'observed_on', bs.observed_on, 'edition', bs.edition)) ORDER BY b.code)
                FROM freight_catalog.berths b JOIN freight_catalog.imports bs ON bs.digest = b.import_digest
                WHERE b.terminal_id = t.id), '[]')
        ) ORDER BY t.code)
        FROM freight_catalog.terminals t JOIN freight_catalog.imports ts ON ts.digest = t.import_digest
        WHERE t.port_id = c.id) AS terminals
""")


class PostgresCatalog:
    def __init__(self, url):
        self._url = url

    @contextmanager
    def _read(self):
        try:
            connection = psycopg.connect(self._url, connect_timeout=3, row_factory=dict_row)
        except (psycopg.OperationalError, psycopg.ProgrammingError) as error:
            raise CatalogUnavailable from error
        try:
            with connection:
                connection.read_only = True
                connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
                connection.execute("SET LOCAL statement_timeout = '5s'")
                yield connection
        except (psycopg.OperationalError, InsufficientPrivilege, InvalidSchemaName, QueryCanceled, UndefinedTable) as error:
            raise CatalogUnavailable from error

    def check_ready(self):
        required = [*CALCULATION_DOCUMENTS, "default-route-ports"]
        with self._read() as connection:
            row = connection.execute("""
                SELECT EXISTS (SELECT 1 FROM freight_catalog.ports WHERE routing IS NOT NULL)
                   AND EXISTS (SELECT 1 FROM freight_catalog.commodities)
                   AND (SELECT count(*) FROM freight_catalog.calculation_documents
                        WHERE name = ANY(%s)) = %s AS ready
                """, (required, len(required))).fetchone()
        if not row["ready"]:
            raise CatalogUnavailable

    def document(self, name):
        with self._read() as connection:
            record = connection.execute(
                "SELECT payload FROM freight_catalog.calculation_documents WHERE name = %s", (name,)
            ).fetchone()
        if record is None:
            raise CatalogUnavailable
        return record["payload"]

    def routing_snapshot(self):
        with self._read() as connection:
            rows = connection.execute(
                'SELECT routing FROM freight_catalog.ports WHERE routing IS NOT NULL ORDER BY code COLLATE "C"'
            ).fetchall()
        if not rows:
            raise CatalogUnavailable
        records = [row["routing"] for row in rows]
        encoded = json.dumps(records, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return index_ports(records), sha256(encoded).hexdigest()

    def estimator_choices(self):
        with self._read() as connection:
            ports = connection.execute('''
                SELECT code, name, country, COALESCE(locode, djpl_code) AS port_code, routing
                FROM freight_catalog.ports ORDER BY code COLLATE "C"
            ''').fetchall()
            rows = connection.execute(
                "SELECT COALESCE(estimator_key, code) AS key, name, kind FROM freight_catalog.commodities ORDER BY lower(name), code"
            ).fetchall()
        routable = [row["routing"] for row in ports if row["routing"] is not None]
        if not rows or not routable:
            raise CatalogUnavailable
        refs = [{key: value for key, value in row.items() if key != "routing"}
                for row in ports if row["routing"] is None]
        refs.sort(key=lambda row: (row["name"].casefold(), row["code"]))
        return {
            "ports": [(row["name"], row["country"]) for row in index_ports(routable).values()],
            "commodities": {row["key"]: row["name"] for row in rows},
            "commodity_kinds": {row["key"]: row["kind"] for row in rows},
            "reference_choices": {"ports": refs},
        }

    def commodity_defaults(self, key):
        with self._read() as connection:
            return connection.execute("""
                SELECT c.name, c.kind, c.sf_min_m3_mt, c.sf_max_m3_mt, c.source_record_id,
                       i.provider, i.reference, i.observed_on, i.edition
                FROM freight_catalog.commodities c JOIN freight_catalog.imports i ON i.digest = c.import_digest
                WHERE COALESCE(c.estimator_key, c.code) = %s
                """, (key,)).fetchone()

    def search(self, dataset, query, limit, offset):
        statement = sql.SQL("""
            SELECT c.*, jsonb_build_object('provider', i.provider, 'reference', i.reference,
                'observed_on', i.observed_on, 'edition', i.edition, 'imported_at', i.imported_at) AS source {details}
            FROM freight_catalog.{table} c JOIN freight_catalog.imports i ON i.digest = c.import_digest
            WHERE strpos(lower({fields}), lower(%s)) > 0
            ORDER BY lower(c.name), c.code
            LIMIT %s OFFSET %s
        """).format(table=sql.Identifier(dataset), fields=SEARCH_FIELDS[dataset],
                    details=TERMINALS if dataset == "ports" else sql.SQL(""))
        with self._read() as connection:
            records = connection.execute(statement, (query, limit + 1, offset)).fetchall()
        items = records[:limit]
        for item in items:
            item["id"] = str(item["id"])
            item.pop("import_digest")
            if dataset == "ports":
                routing = item.pop("routing")
                item["routing_enabled"] = routing is not None
                item["routing_source"] = routing.get("source") if routing else None
                item["terminals"] = item["terminals"] or []
            if dataset == "commodities":
                item.pop("estimator_key")
        return {"items": items, "next_offset": offset + limit if len(records) > limit else None}
