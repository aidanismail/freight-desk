from pathlib import Path
from unittest import TestCase
from unittest.mock import call, patch

from fastapi.testclient import TestClient

from pilog_cfr_dss.api.main import create_app
from pilog_cfr_dss.application.freight_desk import default_case, export_case, import_case
from pilog_cfr_dss.sources.fis import latest_report, parse_report, select_benchmark
from pilog_cfr_dss.sources.route_distance import port_catalog
from pilog_cfr_dss.sources.shipandbunker import MARKETS, market_url, route_market


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/fd3_risk_pilog_open_hire.json"


class FreightApiTests(TestCase):
    def setUp(self):
        self.client = TestClient(create_app(risk_enabled=True))

    def opened(self):
        response = self.client.post("/api/v1/cases/import", content=FIXTURE.read_bytes())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["case"]

    def test_import_evaluate_and_export(self):
        case = self.opened()
        response = self.client.post("/api/v1/evaluate", json={"case": case})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertIn("Kajian beli FFA", result["brief"])
        self.assertIn("44.929,46", result["brief"])
        self.assertIn("-1.684,24", result["brief"])
        self.assertEqual(len(result["brief"].split("\n## ")), 6)
        exported = self.client.post("/api/v1/cases/export", json={"case": case})
        self.assertEqual(exported.status_code, 200, exported.text)
        self.assertEqual(import_case(exported.content), case)

    def test_scope_confirmation_applies_after_edit_and_clause_needs_reference(self):
        case = self.opened()
        risk = case["risk_assessment"]
        risk["scope"] = "confirm"
        risk["clauses"] = {"freight": {"status": "recorded"}}
        edits = {"risk_assessment": risk, "cargo_mt": "28000"}
        response = self.client.post("/api/v1/evaluate", json={"case": case, "edits": edits})
        self.assertEqual(response.status_code, 422)
        risk["clauses"]["freight"].update(reference="DEMO PI–PILOG Pasal 8", coverage="Tarif freight")
        response = self.client.post("/api/v1/evaluate", json={"case": case, "edits": edits})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertTrue(result["result"]["risk_assessment"]["scope_matches"])
        self.assertIn("Klausul / tindak lanjut", result["brief"])

    def test_demo_hides_risk_analysis_without_losing_saved_inputs(self):
        case = self.opened()
        with patch.dict("os.environ", {"FREIGHT_RISK_ENABLED": "0"}):
            demo = TestClient(create_app())
        self.assertFalse(demo.get("/api/v1/catalog").json()["risk_enabled"])
        response = demo.post("/api/v1/evaluate", json={"case": case})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertNotIn("risk_assessment", result["result"])
        self.assertNotIn("Kajian beli FFA", result["brief"])
        self.assertEqual(result["case"]["risk_assessment"], case["risk_assessment"])

    def test_route_change_and_matrix(self):
        case = self.opened()
        load, discharge = ["Kerteh", "Malaysia"], ["Hai Phong", "Vietnam"]
        with patch("pilog_cfr_dss.api.main.bunker_snapshot", return_value=self.bunker("Singapore")):
            changed = self.client.post("/api/v1/cases/route", json={"case": case, "load": load, "discharge": discharge})
        self.assertEqual(changed.status_code, 200, changed.text)
        routed = changed.json()["case"]
        self.assertEqual(routed["ports"]["load"]["name"], "Kerteh")
        self.assertTrue(1150 < float(routed["distance_nm"]) < 1250)
        response = self.client.post("/api/v1/matrix", json={"case": routed, "family": "Handysize", "origins": [load], "destinations": [discharge]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(float(response.json()[0]["delta"]), 0)

    @staticmethod
    def bunker(market):
        prices = {
            "Singapore": {"VLSFO": "831.50", "LSMGO": "1090.00"},
            "Houston": {"VLSFO": "734.50", "LSMGO": "1159.50"},
            "Gibraltar": {"VLSFO": "792.00", "LSMGO": "1251.00"},
        }
        return {"provider": "Ship & Bunker", "market": market, "url": market_url(market),
                "observed_on": "2026-11-27", "fetched_at": "2026-11-27T09:00:00+00:00",
                "prices": prices[market], "snapshot_status": "fetched"}

    def test_every_dropdown_port_has_a_published_bunker_market(self):
        used = set()
        for name, country in port_catalog(ROOT):
            with self.subTest(port=name, country=country):
                port = {"name": name, "country": country}
                market, basis = route_market(port, {"country": "unmapped"})
                self.assertIn(market, MARKETS)
                self.assertEqual(basis, "load")
                self.assertEqual(route_market({"country": "unmapped"}, port), (market, "discharge"))
                used.add(market)
        self.assertEqual(used, set(MARKETS))

    def market_case(self):
        fearnpulse = {"tc_rates": {}, "bunkers": {}, "fetched_at": None}
        return default_case(ROOT, fearnpulse, self.bunker("Singapore"))

    def test_route_reprices_bunker_and_fis_and_preserves_manual_inputs(self):
        barranquilla = ["Barranquilla", "Colombia"]
        jorf = ["Jorf Lasfar", "Morocco"]
        with patch("pilog_cfr_dss.api.main.fetch_prices", side_effect=self.bunker) as fetch, patch(
                "pilog_cfr_dss.api.main.read_prices", return_value=None), patch(
                "pilog_cfr_dss.api.main.save_prices"):
            response = self.client.post("/api/v1/cases/route", json={
                "case": self.market_case(), "load": barranquilla, "discharge": jorf,
            })
            self.assertEqual(response.status_code, 200, response.text)
            case = response.json()["case"]
            self.assertEqual(case["fuel"]["VLSFO"]["value"], "734.5")
            self.assertEqual(case["fuel"]["LSMGO"]["value"], "1159.5")
            self.assertEqual(case["fuel"]["VLSFO"]["source_reference"], market_url("Houston"))
            self.assertEqual(case["profiles"]["Handysize"]["hire_usd_day"], "18430")
            self.assertEqual(case["profiles"]["Supramax"]["hire_usd_day"], "23129")
            self.assertEqual(case["sources"]["profiles.Handysize.hire_usd_day"]["scope"], "regional_basket")
            response = self.client.post("/api/v1/cases/route", json={
                "case": case, "load": jorf, "discharge": ["Bontang", "Indonesia"],
                "edits": {"fuel.VLSFO.value": "810.3", "profiles.Handysize.hire_usd_day": "14000"},
            })
        self.assertEqual(response.status_code, 200, response.text)
        case = response.json()["case"]
        self.assertEqual(fetch.call_args_list, [call("Houston"), call("Gibraltar")])
        self.assertEqual(case["fuel"]["VLSFO"]["value"], "810.3")
        self.assertEqual(case["sources"]["fuel.VLSFO.value"]["status"], "manual_override")
        self.assertEqual(case["fuel"]["LSMGO"]["value"], "1251.0")
        self.assertEqual(case["fuel"]["LSMGO"]["market"], "Gibraltar")
        self.assertEqual(case["profiles"]["Handysize"]["hire_usd_day"], "14000")
        self.assertEqual(case["profiles"]["Supramax"]["hire_usd_day"], "23569")
        self.assertEqual(case["sources"]["profiles.Supramax.hire_usd_day"]["scope"], "class_average")

    def test_route_fetch_failure_does_not_use_prior_market_prices(self):
        with patch("pilog_cfr_dss.api.main.fetch_prices", side_effect=OSError), patch(
                "pilog_cfr_dss.api.main.read_prices", return_value=None) as read:
            response = self.client.post("/api/v1/cases/route", json={
                "case": self.market_case(), "load": ["Barranquilla", "Colombia"], "discharge": ["Jorf Lasfar", "Morocco"],
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(read.call_args.args[1], "Houston")
        fuel = response.json()["case"]["fuel"]["LSMGO"]
        self.assertEqual(fuel["market"], "Houston")
        self.assertEqual(fuel["snapshot_status"], "unavailable")
        self.assertIsNone(fuel["value"])

    def test_local_fis_report_when_provisioned(self):
        folder = ROOT / "data/sources/market/fis"
        source = next(folder.glob("*2026-10-30.pdf"), None)
        if source is None:
            self.skipTest("PDF historis disiapkan lokal untuk demo")
        snapshot = parse_report(source)
        self.assertEqual(snapshot["observed_on"], "2026-10-30")
        self.assertEqual(snapshot["series"]["HS7TC"]["value"], "18255")
        self.assertEqual(snapshot["series"]["S11TC"]["value"], "23569")
        self.assertEqual(snapshot["series"]["Handysize Pacific 3TC"]["value"], "18179")
        self.assertEqual(snapshot["series"]["Supramax Pacific 3TC"]["value"], "23450")
        self.assertEqual(select_benchmark(snapshot, "Handysize", {"country": "Indonesia"}, {"country": "Vietnam"})[:2],
                         ("Handysize Pacific 3TC", "regional_basket"))
        self.assertEqual(select_benchmark(snapshot, "Supramax", {"country": "Indonesia"}, {"country": "India"})[:2],
                         ("S11TC", "class_average"))
        self.assertEqual(select_benchmark(snapshot, "Supramax", {"country": "Colombia"}, {"country": "Morocco"})[:2],
                         ("Supramax Atlantic 3TC", "regional_basket"))
        self.assertEqual(latest_report(ROOT)["source_sha256"], snapshot["source_sha256"])

    def test_default_falls_back_when_market_sources_are_unavailable(self):
        with patch("pilog_cfr_dss.api.main.fetch_snapshot", side_effect=OSError), patch(
                "pilog_cfr_dss.api.main.verify_benchmarks", side_effect=OSError), patch(
                "pilog_cfr_dss.api.main.fetch_prices", side_effect=OSError), patch(
                "pilog_cfr_dss.api.main.read_prices", return_value=None):
            response = self.client.get("/api/v1/cases/default")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["market_fallback"])
        self.assertEqual(body["case"]["profile_source"]["live_verification"]["status"], "unavailable")
        self.assertIsNone(body["case"]["fuel"]["VLSFO"]["value"])
        self.assertEqual(self.client.post("/api/v1/evaluate", json={"case": body["case"]}).status_code, 422)
        manual = self.client.post("/api/v1/evaluate", json={"case": body["case"], "edits": {
            "fuel.VLSFO.value": "800", "fuel.LSMGO.value": "1050",
        }})
        self.assertEqual(manual.status_code, 200, manual.text)

    def test_new_case_reloads_bunker_prices_even_if_tc_fetch_fails(self):
        from pilog_cfr_dss.sources.shipandbunker import URL
        first = {"provider": "Ship & Bunker", "url": URL, "observed_on": "2026-11-26",
                 "fetched_at": "2026-11-26T08:00:00+00:00", "prices": {"VLSFO": "811.50", "LSMGO": "1077.50"}}
        second = {**first, "observed_on": "2026-11-27", "fetched_at": "2026-11-27T08:00:00+00:00",
                  "prices": {"VLSFO": "831.50", "LSMGO": "1090.00"}}
        with patch("pilog_cfr_dss.api.main.fetch_snapshot", side_effect=OSError), patch(
                "pilog_cfr_dss.api.main.verify_benchmarks", side_effect=OSError), patch(
                "pilog_cfr_dss.api.main.fetch_prices", side_effect=[first, second, OSError]) as fetch, patch(
                "pilog_cfr_dss.api.main.read_prices", side_effect=[None, first, second]), patch(
                "pilog_cfr_dss.api.main.save_prices"):
            responses = [self.client.get("/api/v1/cases/default") for _ in range(3)]
        self.assertEqual(fetch.call_count, 3)
        self.assertTrue(all(response.headers["Cache-Control"] == "no-store" for response in responses))
        prices = [response.json()["case"]["fuel"]["VLSFO"] for response in responses]
        self.assertEqual([item["value"] for item in prices], ["811.5", "831.5", "831.5"])
        self.assertEqual([item["snapshot_status"] for item in prices], ["fetched", "fetched", "cached"])
        self.assertEqual(prices[-1]["source_observed_on"], "2026-11-27")

    def test_legacy_benchmark_data_is_retired_without_repricing(self):
        case = self.opened()
        case["kobc_snapshot"] = {"classes": {}}
        case["sources"]["profiles.Handysize.hire_usd_day"] = {"status": "market_benchmark", "observed_on": "2026-11-19"}
        imported = import_case(export_case(case))
        self.assertNotIn("kobc_snapshot", imported)
        self.assertEqual(imported["profiles"]["Handysize"]["hire_usd_day"], "16353")
        self.assertEqual(imported["sources"]["profiles.Handysize.hire_usd_day"]["status"], "historical_replay")
