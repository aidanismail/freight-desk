import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import call, patch

from fastapi.testclient import TestClient

from pilog_cfr_dss.api.main import create_app, normalize_inputs
from pilog_cfr_dss.application.freight_desk import default_case, export_case, import_case
from pilog_cfr_dss.calculations.freight_desk import _scenario
from pilog_cfr_dss.sources.fis import MEDIA_URL, latest_report, parse_report, refresh_report, select_benchmark
from pilog_cfr_dss.sources.route_distance import port_catalog
from pilog_cfr_dss.sources.shipandbunker import MARKETS, market_url, route_market


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/fd3_bontang_hai_phong.json"
PACKAGED_FIS = ROOT / "data/market_snapshots/fis/tc-rates_2026-10-30.json"


class FreightApiTests(TestCase):
    def setUp(self):
        self.client = TestClient(create_app())
        self.fis = json.loads(PACKAGED_FIS.read_text(encoding="utf-8"))
        self.enterContext(patch("pilog_cfr_dss.api.main.latest_report", return_value=self.fis))
        self.enterContext(patch("pilog_cfr_dss.application.freight_desk.latest_report", return_value=self.fis))
        self.enterContext(patch("pilog_cfr_dss.api.main.refresh_report", return_value=self.fis))

    def opened(self):
        response = self.client.post("/api/v1/cases/import", content=FIXTURE.read_bytes())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["case"]

    def test_ammonia_uses_98_percent_tanks_and_costs_a_return_leg(self):
        case = self.market_case()
        switched = self.client.post("/api/v1/cases/commodity", json={
            "case": case, "edits": {"commodity": "ammonia", "cargo_mt": "3000"},
        })
        self.assertEqual(switched.status_code, 200, switched.text)
        ammonia = switched.json()["case"]
        self.assertEqual(set(ammonia["profiles"]), {"SR", "Handy SR"})
        for quantity, family, status in (("3000", "SR", "INPUT_ERROR"),
                                         ("4000", "Handy SR", "INPUT_ERROR"),
                                         ("15000", "Handy SR", "CAPACITY_FAIL")):
            screen = self.client.post("/api/v1/cases/vessel-screen", json={
                "case": ammonia, "edits": {"cargo_mt": quantity}
            }).json()
            self.assertEqual((screen["vessel_class"], screen["status"]), (family, status))
        self.assertEqual(screen["limit_mt"], "14747.04000")
        result = self.client.post("/api/v1/evaluate", json={"case": ammonia, "edits": {
            "profiles.SR.hire_usd_day": "16000",
            "profiles.SR.bunkers_allowance_mt": "300",
            "profiles.SR.constants_allowance_mt": "200",
        }})
        self.assertEqual(result.status_code, 200, result.text)
        nominal = result.json()["result"]["classes"]["SR"]["nominal"]
        self.assertTrue(nominal["feasible"])
        self.assertEqual(nominal["capacity"]["limit_mt"], "3778.073")
        legs = {row["activity"]: row for row in nominal["ledger"]}
        self.assertEqual(legs["Laut ballast"]["days"], legs["Laut bermuatan"]["days"])
        restored = self.client.post("/api/v1/cases/commodity", json={
            "case": ammonia, "edits": {"commodity": "urea_granular"}
        }).json()["case"]
        self.assertEqual(restored["profiles"], normalize_inputs(case)["profiles"])

    def test_import_evaluate_and_export(self):
        case = self.opened()
        response = self.client.post("/api/v1/evaluate", json={"case": case})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertIn("Indikasi freight", result["brief"])
        self.assertIn("TCE (USD/hari)", result["brief"])
        self.assertEqual(len(result["brief"].split("\n## ")), 6)
        exported = self.client.post("/api/v1/cases/export", json={"case": case})
        self.assertEqual(exported.status_code, 200, exported.text)
        self.assertEqual(import_case(exported.content), case)

    def test_automatic_capacity_selection_only_costs_the_selected_class(self):
        case = self.market_case()
        for cargo, expected in ((30000, "Handysize"), (35000, "Handysize"), (45000, "Supramax"), (60000, "Ultramax"), (70000, "Ultramax")):
            with self.subTest(cargo=cargo), patch("pilog_cfr_dss.calculations.freight_desk._scenario", wraps=_scenario) as scenario:
                response = self.client.post("/api/v1/evaluate", json={"case": case, "edits": {"cargo_mt": str(cargo)}})
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                result = body["result"]
                self.assertEqual(list(result["classes"]), [expected])
                self.assertEqual({item.args[1] for item in scenario.call_args_list}, {expected})
                self.assertEqual(result["classes"][expected]["nominal"]["feasible"], cargo < 70000)
                if cargo == 35000:
                    self.assertFalse(result["classes"][expected]["maximum"]["feasible"])
                self.assertNotIn("Formula FD.", body["brief"])
                self.assertNotIn("SHA-256", body["brief"])

    def test_vessel_preview_recalculates_nominal_limits_without_running_freight(self):
        case = self.market_case()
        case["distance_nm"] = None
        case["fuel"]["VLSFO"]["value"] = None
        scenarios = [
            ({"cargo_mt": "30000"}, "Handysize", "FITS"),
            ({"cargo_mt": "45000"}, "Supramax", "FITS"),
            ({"cargo_mt": "30000", "stowage_factor_m3_mt": "2"}, "Supramax", "FITS"),
            ({"cargo_mt": "70000"}, "Ultramax", "CAPACITY_FAIL"),
        ]
        with patch("pilog_cfr_dss.calculations.freight_desk._scenario", wraps=_scenario) as scenario:
            for edits, family, status in scenarios:
                with self.subTest(edits=edits):
                    response = self.client.post("/api/v1/cases/vessel-screen", json={"case": case, "edits": edits})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual((response.json()["vessel_class"], response.json()["status"]), (family, status))
            scenario.assert_not_called()

    def test_vessel_preview_waits_for_incomplete_numeric_fields(self):
        case = self.market_case()
        for edits in ({"cargo_mt": None}, {"cargo_mt": "0"}, {"stowage_factor_m3_mt": None}):
            with self.subTest(edits=edits):
                result = self.client.post("/api/v1/cases/vessel-screen", json={"case": case, "edits": edits})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertIsNone(result.json())
                evaluated = self.client.post("/api/v1/evaluate", json={"case": case, "edits": edits})
                if "cargo_mt" in edits:
                    self.assertEqual(evaluated.status_code, 422, evaluated.text)

    def test_requested_class_has_its_own_brief_and_rename_survives_round_trip(self):
        case = self.opened()
        response = self.client.post("/api/v1/evaluate", json={
            "case": case, "vessel_class": "Supramax", "edits": {"case_name": "  Offer test  "},
        })
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(list(body["result"]["classes"]), ["Supramax"])
        self.assertNotIn("Handysize", body["brief"])
        self.assertEqual(body["case"]["case_name"], "Offer test")
        exported = self.client.post("/api/v1/cases/export", json={
            "case": body["case"], "edits": {"case_name": "Offer revised"},
        })
        self.assertEqual(exported.status_code, 200, exported.text)
        self.assertEqual(import_case(exported.content)["case_name"], "Offer revised")

    def test_public_terms_use_codes_without_exposing_factors(self):
        terms = self.client.get("/api/v1/catalog").json()["terms"]
        self.assertEqual(len(terms), 23)
        self.assertTrue(terms["SHEX0"]["label"].startswith("SHEX ·"))
        self.assertTrue(terms["THEX3"]["label"].startswith("THEX3 ·"))
        self.assertTrue(all(set(term) == {"label"} for term in terms.values()))

    def test_legacy_package_and_draft_keep_freight_inputs(self):
        case = self.opened()
        legacy = {**case, "risk_assessment": {"version": "legacy"}}
        imported = self.client.post("/api/v1/cases/import", content=export_case(legacy))
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertEqual(imported.json()["case"], case)
        response = self.client.post("/api/v1/evaluate", json={
            "case": legacy, "edits": {"risk_assessment": legacy["risk_assessment"]},
        })
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertNotIn("risk_assessment", result["result"])
        self.assertEqual(result["case"], case)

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

    def test_port_change_selects_fis_route_before_basket(self):
        case = self.market_case()
        with patch("pilog_cfr_dss.api.main.bunker_snapshot", return_value=self.bunker("Singapore")):
            def change(discharge, edits=None):
                response = self.client.post("/api/v1/cases/route", json={
                    "case": case, "load": ["Bontang", "Indonesia"], "discharge": discharge, "edits": edits or {},
                })
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()["case"]

            case = change(["Zhanjiang", "China"])
            path = "profiles.Supramax.hire_usd_day"
            self.assertEqual(case["sources"][path]["benchmark_code"], "S10")
            self.assertEqual(case["profiles"]["Supramax"]["hire_usd_day"], "18047")
            self.assertEqual(case["sources"]["profiles.Handysize.hire_usd_day"]["benchmark_code"], "HS5_38")
            self.assertEqual(change(["Hai Phong", "Vietnam"])["sources"][path]["benchmark_code"], "Supramax Pacific 3TC")
            self.assertEqual(change(["Haldia", "India"])["sources"][path]["benchmark_code"], "S8")
            self.assertEqual(change(["Haldia", "India"], {path: "18047"})["sources"][path]["status"], "manual_override")

    def test_fis_public_refresh_prefers_valid_latest_and_keeps_it_on_failure(self):
        newest = "https://fisapp.com/wp-content/uploads/2026/11/Freight-Index-Report-2026-11-27.pdf"
        previous = "https://fisapp.com/wp-content/uploads/2026/11/Freight-Index-Report-2026-11-26.pdf"
        media = json.dumps([{"source_url": previous}, {"source_url": newest},
                            {"source_url": newest.replace("fisapp.com", "example.com")}]).encode()
        snapshot = {**self.fis, "observed_on": "2026-11-26"}
        with patch("pilog_cfr_dss.sources.fis.latest_report", return_value=None), patch(
                "pilog_cfr_dss.sources.fis.save_report") as save, patch(
                "pilog_cfr_dss.sources.fis.read_public", side_effect=[media, OSError(), b"pdf"]) as read, patch(
                "pilog_cfr_dss.sources.fis.parse_report_bytes", return_value=snapshot):
            result = refresh_report(ROOT)
        self.assertEqual(result["source_url"], previous)
        self.assertEqual([request.args[0] for request in read.call_args_list], [MEDIA_URL, newest, previous])
        save.assert_called_once_with(result, ROOT / "runtime/fis")
        with patch("pilog_cfr_dss.sources.fis.latest_report", return_value=result), patch(
                "pilog_cfr_dss.sources.fis.read_public", side_effect=OSError):
            self.assertEqual(refresh_report(ROOT)["observed_on"], "2026-11-26")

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
        self.assertEqual(snapshot["series"]["HS4_38"]["value"], "18557")
        self.assertEqual(select_benchmark(snapshot, "Handysize", {"country": "Indonesia"}, {"country": "Vietnam"})[:2],
                         ("Handysize Pacific 3TC", "regional_basket"))
        self.assertEqual(select_benchmark(snapshot, "Supramax", {"country": "Indonesia"}, {"country": "India"})[:2],
                         ("S11TC", "class_average"))
        self.assertEqual(select_benchmark(snapshot, "Supramax", {"country": "Colombia"}, {"country": "Morocco"})[:2],
                         ("Supramax Atlantic 3TC", "regional_basket"))
        self.assertEqual(self.fis["source_sha256"], snapshot["source_sha256"])
        self.assertEqual(self.fis["series"], snapshot["series"])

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

    def test_market_refresh_preserves_the_case_and_manual_inputs(self):
        case = self.market_case()
        bunker = self.bunker("Singapore")
        bunker["prices"]["LSMGO"] = "1100"
        fearnpulse = {"tc_rates": {}, "bunkers": {}, "fetched_at": "2026-11-28T09:00:00+00:00"}
        with patch("pilog_cfr_dss.api.main.bunker_snapshot", return_value=bunker) as fetch, patch(
                "pilog_cfr_dss.api.main.fearnpulse_snapshot", return_value=(fearnpulse, False)), patch(
                "pilog_cfr_dss.api.main.baltic_status", return_value={"status": "verified"}), patch(
                "pilog_cfr_dss.api.main.default_case") as defaults:
            response = self.client.post("/api/v1/cases/refresh-market", json={"case": case, "edits": {
                "case_name": "Draft test", "cargo_mt": "33000", "distance_nm": "4100",
                "fuel.VLSFO.value": "820", "profiles.Handysize.hire_usd_day": "16000",
            }})
            defaults.assert_not_called()
        fetch.assert_called_once_with(ROOT, "Singapore")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        result = response.json()
        refreshed = result["case"]
        self.assertTrue(result["prices_changed"])
        self.assertEqual(refreshed["case_id"], case["case_id"])
        self.assertEqual(refreshed["ports"], normalize_inputs(case)["ports"])
        self.assertEqual((refreshed["case_name"], refreshed["cargo_mt"], refreshed["distance_nm"]),
                         ("Draft test", "33000", "4100"))
        self.assertEqual(refreshed["fuel"]["VLSFO"]["value"], "820.0")
        self.assertEqual(refreshed["fuel"]["LSMGO"]["value"], "1100.0")
        self.assertEqual(refreshed["profiles"]["Handysize"]["hire_usd_day"], "16000")
        self.assertEqual(refreshed["market_snapshot"], fearnpulse)
        self.assertEqual(refreshed["profile_source"]["live_verification"], {"status": "verified"})

    def test_market_refresh_keeps_same_hub_prices_when_source_is_unavailable(self):
        case = self.market_case()
        with patch("pilog_cfr_dss.api.main.bunker_snapshot", return_value={"market": "Singapore"}), patch(
                "pilog_cfr_dss.api.main.fearnpulse_snapshot", return_value=(None, True)), patch(
                "pilog_cfr_dss.api.main.baltic_status", return_value={"status": "unavailable"}):
            response = self.client.post("/api/v1/cases/refresh-market", json={"case": case})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertTrue(result["market_fallback"])
        self.assertFalse(result["prices_changed"])
        self.assertEqual(result["case"]["fuel"]["VLSFO"]["value"], "831.5")
        self.assertEqual(result["case"]["fuel"]["VLSFO"]["snapshot_status"], "cached")
