"""Initialize the internal catalogs, preview or publish a file, and generate a catalog password."""
import argparse
import json
from os import environ
from pathlib import Path
from secrets import token_urlsafe
import sys

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from freight_desk.catalogs.imports import import_file, initialize
from freight_desk.catalogs.storage import CatalogUnavailable
from freight_desk.catalogs.supabase import render_reader_url, setup_supabase


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("password", help="Generate a password for the staff catalog.")
    commands.add_parser("render-url", help="Output the saved read-only Supabase connection for Render.")
    commands.add_parser("init", help="Create the schema and seed the checked-in Freight Desk defaults.")
    supabase = commands.add_parser("setup-supabase", help="Seed a hosted Supabase project and set up its read-only API login.")
    supabase.add_argument("--ca", type=Path, help="Path to the Supabase server root certificate for the first setup.")
    batch = commands.add_parser("import", help="Preview a reviewed, normalized JSON data file.")
    batch.add_argument("file", type=Path)
    batch.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "password":
            print(token_urlsafe(24))
        elif args.action == "render-url":
            print(render_reader_url(ROOT))
        elif args.action == "setup-supabase":
            print(json.dumps(setup_supabase(ROOT, args.ca)))
        else:
            url = environ.get("FREIGHT_DESK_CATALOG_WRITER_URL") or environ.get("FREIGHT_DESK_DATABASE_URL")
            if not url:
                raise ValueError("Set FREIGHT_DESK_CATALOG_WRITER_URL or FREIGHT_DESK_DATABASE_URL.")
            result = initialize(url, ROOT) if args.action == "init" else import_file(
                url, args.file, publish=args.publish
            )
            print(json.dumps(result))
    except (psycopg.OperationalError, CatalogUnavailable):
        parser.exit(1, "Could not connect to PostgreSQL. Check that it is running and verify the database settings.\n")
    except psycopg.errors.UniqueViolation as error:
        parser.exit(1, f"Catalog identity conflict ({error.diag.constraint_name}). Review the codes and identifiers.\n")
    except (ValueError, OSError, psycopg.DatabaseError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
