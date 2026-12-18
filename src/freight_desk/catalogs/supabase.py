"""Set up a hosted Supabase catalog for the local Freight Desk workspace."""
from getpass import GetPassWarning, getpass
import json
from pathlib import Path
import re
from secrets import token_hex, token_urlsafe
from warnings import catch_warnings, simplefilter

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from freight_desk.catalogs.imports import initialize
from freight_desk.catalogs.storage import PostgresCatalog


def supabase_connection(uri, certificate):
    try:
        details = conninfo_to_dict(uri.replace("[YOUR-PASSWORD]", "").replace("[YOUR-DATABASE-PASSWORD]", ""))
    except psycopg.ProgrammingError:
        raise ValueError("Paste the URI from Supabase Connect → Session pooler.") from None
    user = details.get("user", "")
    host = details.get("host", "")
    if (not re.fullmatch(r"postgres\.[a-z0-9]+", user) or details.get("port") != "5432"
            or not re.fullmatch(r"[a-z0-9-]+\.pooler\.supabase\.com", host)
            or details.get("dbname") != "postgres"):
        raise ValueError("Use the owner URI from Supabase Connect → Session pooler on port 5432.")
    return {
        "host": host, "port": "5432", "dbname": "postgres", "user": user,
        "password": details.get("password") or "",
        "sslmode": "verify-full", "sslrootcert": str(certificate),
    }


def grant_reader(writer_url, reader_url):
    reader = conninfo_to_dict(reader_url)
    role_name = reader["user"].split(".", 1)[0]
    role = sql.Identifier(role_name)
    with psycopg.connect(writer_url, connect_timeout=10) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('freight-desk-catalog-reader'))")
        exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role_name,)).fetchone()
        if not exists:
            connection.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(role, sql.Literal(reader["password"])))
        for command in (
            "GRANT USAGE ON SCHEMA freight_catalog TO {}",
            "GRANT SELECT ON ALL TABLES IN SCHEMA freight_catalog TO {}",
            "ALTER DEFAULT PRIVILEGES IN SCHEMA freight_catalog GRANT SELECT ON TABLES TO {}",
        ):
            connection.execute(sql.SQL(command).format(role))


def setup_supabase(root: Path, certificate: Path | None):
    config = root / "runtime/catalog-supabase.json"
    if config.exists():
        settings = json.loads(config.read_text(encoding="utf-8-sig"))
    else:
        if certificate is None or not certificate.is_file():
            raise ValueError("Download the Supabase server root certificate and pass its path with --ca.")
        try:
            with catch_warnings():
                simplefilter("error", GetPassWarning)
                owner = supabase_connection(getpass("Supabase Session pooler URI (hidden): ").strip(),
                                            certificate.resolve())
                if not owner["password"]:
                    owner["password"] = getpass("Supabase database password (hidden): ")
        except (EOFError, GetPassWarning):
            raise ValueError("Run setup from an interactive terminal that supports hidden password input.") from None
        if not owner["password"]:
            raise ValueError("Enter the database password you created in Supabase.")
        writer_url = make_conninfo(**owner)
        with psycopg.connect(writer_url, connect_timeout=10) as connection:
            connection.execute("SELECT 1")
        project_ref = owner["user"].split(".", 1)[1]
        reader_user = f"freight_desk_reader_{token_hex(4)}.{project_ref}"
        reader_url = make_conninfo(writer_url, user=reader_user, password=token_hex(24))
        settings = {"writer_url": writer_url, "database_url": reader_url, "catalog_password": token_urlsafe(24)}
        config.parent.mkdir(parents=True, exist_ok=True)
        # Save generated credentials before applying changes so an interrupted run can resume.
        with config.open("x", encoding="utf-8") as stream:
            json.dump(settings, stream, indent=2)

    result = initialize(settings["writer_url"], root)
    try:
        grant_reader(settings["writer_url"], settings["database_url"])
    except psycopg.OperationalError:
        raise
    except psycopg.DatabaseError:
        raise ValueError("Could not create or grant the catalog reader role. Check the Supabase owner account.") from None
    catalog = PostgresCatalog(settings["database_url"])
    choices = catalog.estimator_choices()
    return {**result, "ports": len(choices["ports"]), "commodities": len(choices["commodities"]),
            "config": str(config.relative_to(root))}


def render_reader_url(root: Path):
    try:
        settings = json.loads((root / "runtime/catalog-supabase.json").read_text(encoding="utf-8-sig"))
        database_url = settings["database_url"]
        details = conninfo_to_dict(database_url)
    except (KeyError, TypeError, psycopg.ProgrammingError):
        raise ValueError("Review the saved Supabase read-only connection settings.") from None
    if not details.get("user", "").startswith("freight_desk_reader_"):
        raise ValueError("Use the read-only catalog login created by setup-supabase.")
    return make_conninfo(database_url, sslmode="verify-full", sslrootcert="/etc/secrets/supabase-ca.crt")
