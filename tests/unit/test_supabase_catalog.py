import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from psycopg.conninfo import conninfo_to_dict

from freight_desk.catalogs.supabase import render_reader_url, supabase_connection


class SupabaseConnectionTests(TestCase):
    def test_render_uses_reader_credentials_and_linux_certificate_path(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "runtime/catalog-supabase.json"
            config.parent.mkdir()
            config.write_text(json.dumps({
                "writer_url": "user=postgres.dev123 password=owner",
                "database_url": "user=freight_desk_reader_test.dev123 password=reader sslrootcert='C:/private/root.crt'",
            }), encoding="utf-8")
            rendered = conninfo_to_dict(render_reader_url(root))
            self.assertEqual(rendered["user"], "freight_desk_reader_test.dev123")
            self.assertEqual(rendered["password"], "reader")
            self.assertEqual(rendered["sslmode"], "verify-full")
            self.assertEqual(rendered["sslrootcert"], "/etc/secrets/supabase-ca.crt")
    def test_session_pooler_template_uses_verified_tls(self):
        details = supabase_connection(
            "postgresql://postgres.dev123:[YOUR-DATABASE-PASSWORD]@aws-0-ap-southeast-1.pooler.supabase.com:5432/postgres",
            Path("supabase-ca.cer"),
        )
        self.assertEqual(details["password"], "")
        self.assertEqual(details["sslmode"], "verify-full")
        self.assertEqual(details["sslrootcert"], "supabase-ca.cer")
        self.assertEqual(details["user"], "postgres.dev123")

    def test_full_uri_decodes_password_and_ignores_unsafe_options(self):
        details = supabase_connection(
            "postgresql://postgres.dev123:a%40b%23c@aws-0-test.pooler.supabase.com:5432/postgres?sslmode=disable",
            Path("supabase-ca.cer"),
        )
        self.assertEqual(details["password"], "a@b#c")
        self.assertEqual(details["sslmode"], "verify-full")

    def test_rejects_non_session_and_non_supabase_endpoints(self):
        for target in ("aws-0-test.pooler.supabase.com:6543", "pooler.example.org:5432"):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "Session pooler"):
                supabase_connection(f"postgresql://postgres.dev123:test@{target}/postgres", Path("supabase-ca.cer"))
