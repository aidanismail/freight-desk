"""PostgreSQL checks run against a fresh database on the configured test server."""
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4
import json
import os

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from freight_desk.api.catalog_access import COOKIE, LOGIN_WINDOW_SECONDS, MAX_FAILED_ATTEMPTS, SESSION_SECONDS
from freight_desk.api.main import create_app
from freight_desk.application.freight_desk import default_case, export_case
from freight_desk.catalogs.imports import import_file, initialize
from freight_desk.catalogs.storage import PostgresCatalog
from freight_desk.catalogs.storage import CatalogUnavailable
from freight_desk.sources.fearnpulse import latest_saved


ROOT = Path(__file__).resolve().parents[2]
SERVER = os.environ.get("FREIGHT_DESK_TEST_DATABASE_URL")
PASSWORD = "freight-desk-catalog-integration-test-password"


class InternalAccessTests(TestCase):
    def test_unconfigured_catalog_fails_closed(self):
        client = TestClient(create_app(database_url="postgresql://localhost/test"))
        self.assertEqual(client.get("/api/v1/catalog/access").status_code, 404)
        self.assertEqual(client.get("/api/v1/catalog/vessels").status_code, 404)
        self.assertEqual(client.post("/api/v1/catalog/login", json={"password": ""}).status_code, 404)

    def test_password_session_expires_and_logout_revokes_it(self):
        client = TestClient(create_app(database_url="postgresql://localhost/test", catalog_password=PASSWORD),
                            base_url="https://testserver")
        self.assertEqual(client.get("/api/v1/health").json(), {"status": "ok"})
        for dataset in ("ports", "commodities", "vessels"):
            self.assertEqual(client.get(f"/api/v1/catalog/{dataset}").status_code, 401)
        self.assertEqual(client.post("/api/v1/catalog/login", json={"password": "wrong"}).status_code, 401)
        self.assertNotIn(COOKIE, client.cookies)
        with patch("freight_desk.api.catalog_access.monotonic", return_value=1):
            login = client.post("/api/v1/catalog/login", json={"password": PASSWORD})
            self.assertEqual(login.status_code, 200)
            for flag in ("HttpOnly", "Secure", "SameSite=strict", "Path=/api/v1/catalog"):
                self.assertIn(flag, login.headers["set-cookie"])
            self.assertEqual(client.get("/api/v1/catalog/access").json(), {"unlocked": True})
        with patch("freight_desk.api.catalog_access.monotonic", return_value=1 + SESSION_SECONDS):
            self.assertEqual(client.get("/api/v1/catalog/access").status_code, 401)
        client.post("/api/v1/catalog/login", json={"password": PASSWORD})
        session = client.cookies[COOKIE]
        client.post("/api/v1/catalog/logout", json={})
        self.assertEqual(client.get("/api/v1/catalog/access", headers={"Cookie": f"{COOKIE}={session}"}).status_code, 401)

    def test_failed_catalog_logins_are_rate_limited(self):
        client = TestClient(create_app(database_url="postgresql://localhost/test", catalog_password=PASSWORD))
        with patch("freight_desk.api.catalog_access.monotonic", return_value=10):
            for _ in range(MAX_FAILED_ATTEMPTS):
                self.assertEqual(client.post("/api/v1/catalog/login", json={"password": "wrong"}).status_code, 401)
            blocked = client.post("/api/v1/catalog/login", json={"password": PASSWORD})
            self.assertEqual(blocked.status_code, 429)
            self.assertIn("Retry-After", blocked.headers)
        with patch("freight_desk.api.catalog_access.monotonic", return_value=10 + LOGIN_WINDOW_SECONDS):
            self.assertEqual(client.post("/api/v1/catalog/login", json={"password": PASSWORD}).status_code, 200)

    def test_readiness_reports_database_failure_without_changing_liveness(self):
        self.assertEqual(TestClient(create_app()).get("/api/v1/readiness").json(), {"status": "ok", "catalog": "files"})
        client = TestClient(create_app(database_url="postgresql://localhost/test"))
        with patch.object(PostgresCatalog, "check_ready", side_effect=CatalogUnavailable):
            self.assertEqual(client.get("/api/v1/readiness").status_code, 503)
        self.assertEqual(client.get("/api/v1/health").status_code, 200)


@skipUnless(SERVER, "Set FREIGHT_DESK_TEST_DATABASE_URL to run PostgreSQL integration tests.")
class PostgresCatalogTests(TestCase):
    @classmethod
    def setUpClass(cls):
        name = "freight_catalog_test_" + uuid4().hex
        with psycopg.connect(SERVER, autocommit=True) as connection:
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        cls.addClassCleanup(cls.drop_database, name)
        cls.url = make_conninfo(SERVER, dbname=name)
        cls.seed = initialize(cls.url, ROOT)
        cls.catalog = PostgresCatalog(cls.url)
        cls.client = TestClient(create_app(database_url=cls.url, catalog_password=PASSWORD),
                                base_url="https://testserver")
        assert cls.client.post("/api/v1/catalog/login", json={"password": PASSWORD}).status_code == 200

    @staticmethod
    def drop_database(name):
        with psycopg.connect(SERVER, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))

    def write_batch(self, dataset, records, *, vessel_origin=None):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        batch = {"dataset": dataset, "source": {"provider": "Fixture", "reference": "Reviewed test document",
                                                "observed_on": "2026-12-17"}, "records": records}
        if vessel_origin:
            batch["vessel_origin"] = vessel_origin
        path = Path(folder.name) / "batch.json"
        path.write_text(json.dumps(batch), encoding="utf-8")
        return path

    def test_seed_preserves_route_and_frozen_economics(self):
        self.assertEqual(self.seed["ports"], 84)
        self.assertEqual(initialize(self.url, ROOT)["status"], "already_initialized")
        self.assertEqual(self.client.get("/api/v1/readiness").json(), {"status": "ok", "catalog": "postgresql"})
        local_client = TestClient(create_app())
        legacy_catalog = local_client.get("/api/v1/catalog").json()
        database_catalog = self.client.get("/api/v1/catalog").json()
        self.assertCountEqual([port for port in database_catalog["ports"] if port in legacy_catalog["ports"]],
                              legacy_catalog["ports"])
        self.assertEqual({key: database_catalog["commodities"][key] for key in legacy_catalog["commodities"]},
                         legacy_catalog["commodities"])
        self.assertIn("Ultramax", database_catalog["vessel_options"]["urea_granular"])
        self.assertEqual(database_catalog["vessel_options"]["ammonia"], ["SR", "Handy SR"])

        market = latest_saved(ROOT)
        with patch("freight_desk.application.freight_desk.latest_report", return_value=None):
            from_files = default_case(ROOT, market)
            from_db = default_case(ROOT, market, catalogs=self.catalog)
        for key in ("distance_nm", "profiles", "profile_source", "ports"):
            self.assertEqual(from_db[key], from_files[key])
        self.assertEqual(from_db["sources"]["distance_nm"]["provider"], from_files["sources"]["distance_nm"]["provider"])

        for client in (local_client, self.client):
            result = client.post("/api/v1/evaluate", json={"case": from_db, "vessel_class": "Handysize",
                "edits": {"profiles.Handysize.hire_usd_day": "14500"}})
            self.assertEqual(result.status_code, 200, result.text)
            calculated = result.json()
            packet = export_case(calculated["case"])
            imported = client.post("/api/v1/cases/import", content=packet).json()["case"]
            replay = client.post("/api/v1/evaluate", json={"case": imported, "vessel_class": "Handysize"}).json()
            self.assertEqual(replay["result"]["classes"], calculated["result"]["classes"])
            self.assertEqual(replay["result"]["input_sha256"], calculated["result"]["input_sha256"])
            self.assertEqual(calculated["case"]["sources"]["profiles.Handysize.hire_usd_day"]["status"], "manual_override")
            load, discharge = ([from_db["ports"][side]["name"], from_db["ports"][side]["country"]]
                               for side in ("load", "discharge"))
            cells = client.post("/api/v1/matrix", json={"case": calculated["case"], "origins": [load],
                                "destinations": [discharge, ["Hai Phong", "Vietnam"]], "family": "Handysize"})
            self.assertEqual(cells.status_code, 200, cells.text)
            if client is local_client:
                file_cells = cells.json()
            else:
                self.assertEqual([row.get("rate") for row in cells.json()], [row.get("rate") for row in file_cells])

        with (patch("freight_desk.api.main.baltic_status") as baltic,
              patch("freight_desk.api.main.fearnpulse_snapshot", return_value=(market, False)),
              patch("freight_desk.api.main.refresh_report", return_value=None) as freightx,
              patch("freight_desk.api.main.refresh_ifchor", return_value=None),
              patch("freight_desk.api.main.fetch_braemar", return_value=None),
              patch("freight_desk.api.main.update_bunker_for_route") as bunker):
            response = self.client.get("/api/v1/cases/default")
        self.assertEqual(response.status_code, 200, response.text)
        baltic.assert_not_called()
        freightx.assert_called_once()
        bunker.assert_called_once()
        default_load = from_db["ports"]["load"]
        duplicate_name = {"code": "test-namesake", "name": default_load["name"], "country": "Test Country",
                          "locode": "XXABC", "longitude": "118.0", "latitude": "0.15", "enable_routing": True}
        import_file(self.url, self.write_batch("ports", [duplicate_name]), publish=True)
        self.assertIn([default_load["name"], "Test Country"], self.client.get("/api/v1/catalog").json()["ports"])
        with patch("freight_desk.application.freight_desk.latest_report", return_value=None):
            self.assertEqual(default_case(ROOT, market, catalogs=self.catalog)["ports"]["load"], default_load)

    def test_import_preview_publish_and_conflict(self):
        vessel = {"code": "test-handy", "name": "Test Handy", "kind": "Handysize",
                  "imo": "9074729", "dwt_mt": "38754.125"}
        path = self.write_batch("vessels", [vessel])
        self.assertEqual(import_file(self.url, path)["status"], "preview")
        self.assertEqual(self.catalog.search("vessels", "test handy", 25, 0)["items"], [])
        self.assertEqual(import_file(self.url, path, publish=True)["status"], "published")
        self.assertEqual(import_file(self.url, path, publish=True)["status"], "already_published")
        results = self.client.get("/api/v1/catalog/vessels", params={"q": "9074729", "limit": 1}).json()["items"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["dwt_mt"], "38754.125")
        self.assertEqual(results[0]["source"]["observed_on"], "2026-12-17")
        clash = self.write_batch("vessels", [
            {**vessel, "code": "test-supra", "kind": "Supramax", "imo": None, "mmsi": "525200001"},
            {**vessel, "code": "conflicting-code"},
        ])
        with self.assertRaises(psycopg.errors.UniqueViolation):
            import_file(self.url, clash, publish=True)
        self.assertEqual(self.catalog.search("vessels", "test-supra", 25, 0)["items"], [])
        tug = {"code": "test-tug", "name": "Test Tug", "kind": "Tug",
               "registration_authority": "DJPL", "registration_number": "Test 001"}
        with self.assertRaisesRegex(ValueError, "External registry imports"):
            import_file(self.url, self.write_batch("vessels", [tug]), publish=True)
        self.assertEqual(import_file(self.url, self.write_batch("vessels", [tug], vessel_origin="local_curated"),
                                     publish=True)["status"], "published")
        mmsi_only = {"code": "test-mmsi-only", "name": "MMSI vessel", "kind": "Handysize", "mmsi": "525200002"}
        import_file(self.url, self.write_batch("vessels", [mmsi_only]), publish=True)
        with self.assertRaisesRegex(ValueError, "conflicting registry identifiers"):
            import_file(self.url, self.write_batch("vessels", [{**mmsi_only, "mmsi": "525200003"}]), publish=True)

    def test_reinitialize_keeps_reviewed_cargo_reference(self):
        cargo = {"code": "ammonium_chloride", "name": "Ammonium chloride", "kind": "dry_bulk",
                 "sf_min_m3_mt": "1.22", "sf_max_m3_mt": "1.349"}
        import_file(self.url, self.write_batch("commodities", [cargo]), publish=True)
        before = self.catalog.commodity_defaults(cargo["code"])
        with TemporaryDirectory() as directory:
            root = Path(directory)
            copytree(ROOT / "data/catalogs", root / "data/catalogs")
            voyage = root / "data/catalogs/voyage-defaults.json"
            settings = json.loads(voyage.read_text(encoding="utf-8"))
            settings["test_reinitialize_marker"] = True
            voyage.write_text(json.dumps(settings), encoding="utf-8")
            self.assertEqual(initialize(self.url, root)["status"], "initialized")
        self.assertEqual(self.catalog.commodity_defaults(cargo["code"]), before)

    def test_reference_catalog_records_keep_terminal_scope_and_calculator_eligibility(self):
        port = {"code": "test-port", "name": "Test Port", "country": "Indonesia", "djpl_code": "TEST",
                "terminals": [{"code": "north", "name": "North Terminal", "berths": [
                    {"code": "one", "name": "Berth 1", "max_draft_m": "8.25"}]}]}
        commodity = {"code": "test-bagged", "name": "Test bagged cargo", "kind": "breakbulk",
                     "packaging": "Bag", "piece_weight_mt": "0.05"}
        for dataset, record in (("ports", port), ("commodities", commodity)):
            import_file(self.url, self.write_batch(dataset, [record]), publish=True)
        item = self.catalog.search("ports", "test-port", 25, 0)["items"][0]
        self.assertFalse(item["routing_enabled"])
        berth = item["terminals"][0]["berths"][0]
        self.assertEqual(berth["max_draft_m"], "8.25")
        self.assertEqual(berth["source"]["provider"], "Fixture")
        calculator = self.client.get("/api/v1/catalog").json()
        self.assertNotIn(["Test Port", "Indonesia"], calculator["ports"])
        self.assertEqual(calculator["commodities"]["test-bagged"], "Test bagged cargo")
        self.assertEqual(calculator["commodity_kinds"]["test-bagged"], "breakbulk")
        self.assertEqual(calculator["commodity_kinds"]["ammonia"], "liquid_bulk")
        self.assertEqual(calculator["commodity_kinds"]["urea_granular"], "dry_bulk")
        self.assertIn({"code": "test-port", "name": "Test Port", "country": "Indonesia", "port_code": "TEST"},
                      calculator["reference_choices"]["ports"])
        reviewed_ammonia = {"code": "ammonia", "name": "Amonia", "kind": "liquid_bulk",
                            "density_mt_m3": "0.6821", "density_basis": "Synthetic test observation"}
        import_file(self.url, self.write_batch("commodities", [reviewed_ammonia]), publish=True)
        self.assertEqual(self.catalog.search("commodities", "ammonia", 25, 0)["items"][0]["density_basis"],
                         "Synthetic test observation")
        self.assertIn("ammonia", self.catalog.estimator_choices()["commodities"])

    def test_imported_port_and_commodities_use_case_defaults_and_replay(self):
        port = {"code": "test-indicative-port", "name": "Test Indicative Port", "country": "Indonesia",
                "djpl_code": "TEST-IND", "longitude": "128.12", "latitude": "-3.69", "enable_routing": True}
        cargoes = [
            {"code": "test-imsbc", "name": "Test IMSBC Cargo", "kind": "dry_bulk", "imsbc_group": "C",
             "sf_min_m3_mt": "1.17", "sf_max_m3_mt": "1.56"},
            {"code": "test-no-sf", "name": "Test Unlisted Factor", "kind": "dry_bulk"},
            {"code": "test-manual-sf", "name": "Test Manual Factor", "kind": "breakbulk"},
        ]
        for dataset, records in (("ports", [port]), ("commodities", cargoes)):
            import_file(self.url, self.write_batch(dataset, records), publish=True)

        demo = TestClient(create_app(database_url=self.url, catalog_password=PASSWORD))
        self.assertIn(["Test Indicative Port", "Indonesia"], demo.get("/api/v1/catalog").json()["ports"])
        case = default_case(ROOT, latest_saved(ROOT), catalogs=self.catalog)
        discharge = case["ports"]["discharge"]
        with patch("freight_desk.api.main.bunker_snapshot", return_value={}):
            route = demo.post("/api/v1/cases/route", json={"case": case, "load": [port["name"], port["country"]],
                              "discharge": [discharge["name"], discharge["country"]]}).json()["case"]
        self.assertGreater(float(route["distance_nm"]), 0)
        self.assertEqual(route["sources"]["distance_nm"]["origin_djpl_code"], port["djpl_code"])
        self.assertEqual(route["sources"]["distance_nm"]["provider"], "Searoute")
        self.assertEqual(route["ports"]["load"]["port_da_usd"], case["ports"]["load"]["port_da_usd"])

        for key, expected, status in (("test-imsbc", "1.56", "imsbc_upper_bound"),
                                      ("test-no-sf", "1.315", "default_assumption"),
                                      ("test-manual-sf", None, "manual_input_required")):
            with self.subTest(commodity=key):
                selected = demo.post("/api/v1/cases/commodity", json={"case": case, "edits": {"commodity": key}})
                self.assertEqual(selected.status_code, 200, selected.text)
                changed = selected.json()["case"]
                self.assertEqual(changed["stowage_factor_m3_mt"], expected)
                self.assertEqual(changed["sources"]["stowage_factor_m3_mt"]["status"], status)
                values = {"cargo_mt": "15000"}
                if expected is None:
                    values["stowage_factor_m3_mt"] = "1.28"
                response = demo.post("/api/v1/evaluate", json={"case": changed, "vessel_class": "Handysize", "edits": values})
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result["market"]["prices"], [])
                self.assertEqual(result["market"]["voyages"], [])
                if expected is None:
                    self.assertIn("Estimasi breakbulk menggunakan model dry bulk", result["brief"])
                    self.assertEqual(result["case"]["sources"]["stowage_factor_m3_mt"]["status"], "manual_override")
                file_api = TestClient(create_app())
                replay = file_api.post("/api/v1/cases/import", content=export_case(result["case"])).json()["case"]
                replay = file_api.post("/api/v1/evaluate", json={"case": replay, "vessel_class": "Handysize"}).json()
                self.assertEqual(replay["result"]["classes"], result["result"]["classes"])
                self.assertEqual(replay["result"]["input_sha256"], result["result"]["input_sha256"])
