import json
from pathlib import Path
from decimal import Decimal, ROUND_CEILING, localcontext
from unittest import TestCase
from unittest.mock import call, patch

from fastapi.testclient import TestClient

from freight_desk.api.main import create_app, normalize_inputs
from freight_desk.application.freight_desk import default_case, export_case, gas_profiles, import_case
from freight_desk.calculations.freight_desk import _scenario
from freight_desk.sources.freightx import REPORT_URL, parse_report, refresh_report
from datetime import datetime, timezone
from freight_desk.sources.route_distance import port_catalog
from freight_desk.sources.shipandbunker import MARKETS, market_url, route_market


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/fd3_bontang_hai_phong.json"
PACKAGED_FREIGHTX = ROOT / "data/market_snapshots/freightx/tc-rates_2026-12-01.json"


class FreightApiTests(TestCase):
    def setUp(self):
        self.client = TestClient(create_app())
        self.enterContext(patch("freight_desk.api.main.refresh_ifchor", return_value=None))
        self.enterContext(patch("freight_desk.api.main.fetch_braemar", return_value=None))
        self.freightx = json.loads(PACKAGED_FREIGHTX.read_text(encoding="utf-8"))
        self.enterContext(patch("freight_desk.api.main.latest_report", return_value=self.freightx))
        self.enterContext(patch("freight_desk.application.freight_desk.latest_report", return_value=self.freightx))
        self.enterContext(patch("freight_desk.api.main.refresh_report", return_value=self.freightx))

    def opened(self):
        response = self.client.post("/api/v1/cases/import", content=FIXTURE.read_bytes())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["case"]

    def test_legacy_fd4_ammonia_recalculates_as_a_one_way_case(self):
        case = normalize_inputs(self.market_case())
        case.pop("capacity_policy")
        profiles, sources, reference = gas_profiles(ROOT)
        ammonia = {**case, "commodity": "ammonia", "cargo_mt": "3000", "profiles": profiles,
                   "profile_source": reference, "sources": {**case["sources"], **sources},
                   "vessel_drafts": {"dry": {key: case[key] for key in
                       ("profiles", "profile_source", "formula_version", "report_snapshot", "sources")}}}
        imported = self.client.post("/api/v1/cases/import", content=export_case(ammonia))
        self.assertEqual(imported.status_code, 200, imported.text)
        ammonia = imported.json()["case"]
        self.assertEqual(set(ammonia["profiles"]), {"SR", "Handy SR"})
        ammonia.pop("stowage_factor_m3_mt")
        ammonia.pop("sf_unit")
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
        self.assertIn("Satu arah (PoL → PoD)", result.json()["brief"])
        self.assertTrue(result.json()["forked"])
        self.assertEqual(set(nominal["legs"]), {"laden"})
        restored = self.client.post("/api/v1/cases/commodity", json={
            "case": {**ammonia, "sf_unit": case["sf_unit"], "stowage_factor_m3_mt": case["stowage_factor_m3_mt"]},
            "edits": {"commodity": "urea_granular"},
        }).json()["case"]
        self.assertEqual(restored["profiles"], normalize_inputs(case)["profiles"])

    def test_import_evaluate_and_export(self):
        case = self.opened()
        response = self.client.post("/api/v1/evaluate", json={"case": case})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertIn("Indikasi freight", result["brief"])
        self.assertIn("TCE (USD/hari)", result["brief"])
        self.assertEqual(len(result["brief"].split("\n## ")), 7)
        exported = self.client.post("/api/v1/cases/export", json={"case": case})
        self.assertEqual(exported.status_code, 200, exported.text)
        self.assertEqual(import_case(exported.content), case)

    def test_automatic_capacity_selection_only_costs_the_selected_class(self):
        case = self.market_case()
        for cargo, expected in ((30000, "Handysize"), (35000, "Supramax"), (45000, "Supramax"),
                                (55000, "Ultramax"), (60000, None), (70000, None)):
            with self.subTest(cargo=cargo), patch("freight_desk.calculations.freight_desk._scenario", wraps=_scenario) as scenario:
                response = self.client.post("/api/v1/evaluate", json={"case": case, "edits": {"cargo_mt": str(cargo)}})
                if expected is None:
                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertIn("melebihi kapasitas", response.json()["detail"])
                    scenario.assert_not_called()
                    continue
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                result = body["result"]
                self.assertEqual(list(result["classes"]), [expected])
                self.assertEqual({item.args[1] for item in scenario.call_args_list}, {expected})
                self.assertTrue(result["classes"][expected]["maximum"]["feasible"])
                self.assertNotIn("Formula FD.", body["brief"])
                self.assertNotIn("SHA-256", body["brief"])

    def test_vessel_preview_recalculates_nominal_limits_without_running_freight(self):
        case = self.market_case()
        case["distance_nm"] = None
        case["fuel"]["VLSFO"]["value"] = None
        scenarios = [
            ({"cargo_mt": "30000"}, "Handysize", "PROVISIONAL"),
            ({"cargo_mt": "45000"}, "Supramax", "PROVISIONAL"),
            ({"cargo_mt": "30000", "stowage_factor_m3_mt": "2"}, "Supramax", "PROVISIONAL"),
            ({"cargo_mt": "70000"}, "Ultramax", "CAPACITY_FAIL"),
        ]
        with patch("freight_desk.calculations.freight_desk._scenario", wraps=_scenario) as scenario:
            for edits, family, status in scenarios:
                with self.subTest(edits=edits):
                    response = self.client.post("/api/v1/cases/vessel-screen", json={"case": case, "edits": edits})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual((response.json()["vessel_class"], response.json()["status"]), (family, status))
            scenario.assert_not_called()

    def test_automatic_selection_uses_upper_tolerance_and_replays_legacy_policy(self):
        case = self.market_case()
        edits = {"cargo_mt": "55000", "tolerance_percent": "10"}
        response = self.client.post("/api/v1/evaluate", json={"case": case, "edits": edits})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        self.assertEqual(result["vessel_class"], "Ultramax")
        self.assertEqual(result["eligible_vessels"], ["Ultramax"])
        self.assertEqual(result["selection_basis"], "full_tolerance")
        rows = result["classes"]["Ultramax"]
        self.assertEqual(Decimal(rows["nominal"]["cargo_mt"]), 55000)
        self.assertEqual(Decimal(rows["maximum"]["cargo_mt"]), 60500)
        self.assertTrue(rows["maximum"]["feasible"])
        for row in rows.values():
            self.assertAlmostEqual(Decimal(row["freight_usd_mt"]) * Decimal(row["cargo_mt"]), Decimal(row["total_usd"]), places=10)
        screen = self.client.post("/api/v1/cases/vessel-screen", json={"case": case, "edits": edits}).json()
        self.assertEqual(screen["vessel_class"], "Ultramax")
        self.assertEqual(screen["smallest_nominal_fit"], "Supramax")

        # A tighter hold-volume limit on Ultramax disqualifies it even though DWT is unchanged.
        tightened = self.client.post("/api/v1/evaluate", json={"case": case, "edits": {
            **edits, "stowage_factor_m3_mt": "1.34",
        }})
        self.assertEqual(tightened.status_code, 422, tightened.text)
        with patch("freight_desk.calculations.freight_desk._scenario", wraps=_scenario) as scenario:
            for family in ("Handysize", "Supramax"):
                rejected = self.client.post("/api/v1/evaluate", json={"case": case, "edits": edits, "vessel_class": family})
                self.assertEqual(rejected.status_code, 422, rejected.text)
            scenario.assert_not_called()

        legacy = dict(case)
        legacy.pop("vessel_selection_policy")
        response = self.client.post("/api/v1/evaluate", json={"case": legacy, "edits": edits})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        result = body["result"]
        self.assertEqual(result["vessel_class"], "Supramax")
        rows = result["classes"]["Supramax"]
        self.assertTrue(rows["nominal"]["feasible"])
        self.assertEqual(Decimal(rows["nominal"]["capacity"]["limit_mt"]).quantize(Decimal("0.01")), Decimal("55026.62"))
        self.assertEqual(Decimal(rows["maximum"]["cargo_mt"]), 60500)
        self.assertEqual(rows["maximum"]["status"], "CAPACITY_FAIL")
        self.assertEqual(result["recommendation"]["status"], "PROVISIONAL")
        self.assertIn("UPPER_TOLERANCE_NOT_FULLY_FEASIBLE", result["recommendation"]["reasons"])
        self.assertIn("Indikasi untuk 55.000,00 MT.", body["brief"])
        self.assertIn("(60.500,00 MT) melebihi kapasitas kapal.", body["brief"])

        nominal_only = self.client.post("/api/v1/evaluate", json={
            "case": case, "edits": {**edits, "tolerance_percent": "0"},
        }).json()["result"]
        self.assertEqual(nominal_only["recommendation"]["status"], "PROVISIONAL")
        self.assertEqual(nominal_only["classes"]["Supramax"]["nominal"], rows["nominal"])

        larger = self.client.post("/api/v1/evaluate", json={
            "case": case, "edits": edits, "vessel_class": "Ultramax",
        }).json()["result"]
        self.assertEqual(larger["recommendation"]["status"], "PROVISIONAL")
        self.assertTrue(larger["classes"]["Ultramax"]["maximum"]["feasible"])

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

    def test_legacy_ultramax_selection_forks_with_current_profiles(self):
        case = self.opened()
        before = self.client.post("/api/v1/evaluate", json={"case": case}).json()
        evaluated = self.client.post("/api/v1/evaluate", json={"case": case, "vessel_class": "Ultramax",
            "use_current_profiles": True, "edits": {
                "cargo_mt": "56000", "ports.load.draft_limit_m": None, "ports.discharge.draft_limit_m": None,
                "profiles.Supramax.hire_usd_day": "21000",
            }})
        self.assertEqual(evaluated.status_code, 200, evaluated.text)
        body = evaluated.json()
        draft = body["case"]
        self.assertTrue(body["forked"])
        self.assertNotEqual(draft["case_id"], case["case_id"])
        self.assertEqual(list(draft["profiles"]), ["Handysize", "Supramax", "Ultramax"])
        self.assertEqual(draft["profiles"]["Supramax"]["dwt_mt"], "58328")
        self.assertEqual(draft["profiles"]["Ultramax"]["dwt_mt"], "63500")
        self.assertEqual(draft["profiles"]["Ultramax"]["hire_usd_day"], "21000")
        self.assertEqual(draft["sources"]["profiles.Ultramax.hire_usd_day"]["status"], "manual_override")
        self.assertEqual(draft["ports"]["load"]["name"], case["ports"]["load"]["name"])
        nominal = body["result"]["classes"]["Ultramax"]["nominal"]
        self.assertTrue(nominal["feasible"])
        self.assertEqual(nominal["hire_rate_usd_day"], "21000")
        self.assertIn("| Indikasi freight | Urea granular | Ultramax |", body["brief"])
        replay = self.client.post("/api/v1/evaluate", json={"case": self.opened()}).json()
        self.assertEqual(replay["result"]["input_sha256"], before["result"]["input_sha256"])
        self.assertEqual(replay["result"]["classes"], before["result"]["classes"])

    def test_case_package_retains_ultramax_selection_and_can_save_a_draft(self):
        case = self.market_case()
        evaluated = self.client.post("/api/v1/evaluate", json={"case": case, "vessel_class": "Ultramax"})
        self.assertEqual(evaluated.status_code, 200, evaluated.text)
        saved = self.client.post("/api/v1/cases/export", json={"case": evaluated.json()["case"]})
        self.assertEqual(saved.status_code, 200, saved.text)
        opened = self.client.post("/api/v1/cases/import", content=saved.content).json()["case"]
        self.assertEqual(opened["vessel_choice"], "Ultramax")
        replay = self.client.post("/api/v1/evaluate", json={"case": opened})
        self.assertEqual(replay.json()["result"]["classes"], evaluated.json()["result"]["classes"])

        exported_draft = self.client.post("/api/v1/cases/export", json={"case": opened, "edits": {
            "distance_nm": None, "fuel.VLSFO.value": None, "vessel_choice": None,
        }})
        self.assertEqual(exported_draft.status_code, 200, exported_draft.text)
        draft = self.client.post("/api/v1/cases/import", content=exported_draft.content)
        self.assertEqual(draft.status_code, 200, draft.text)
        incomplete = draft.json()["case"]
        self.assertNotIn("vessel_choice", incomplete)
        self.assertIsNone(incomplete["distance_nm"])
        self.assertIsNone(incomplete["fuel"]["VLSFO"]["value"])
        self.assertEqual(self.client.post("/api/v1/evaluate", json={"case": incomplete}).status_code, 422)

    def test_vessel_catalog_and_preview_match_the_selected_profile(self):
        options = self.client.get("/api/v1/catalog").json()["vessel_options"]
        self.assertEqual(options["urea_granular"], ["Handysize", "Supramax", "Ultramax"])
        self.assertEqual(options["ammonia"], ["SR", "Handy SR"])
        response = self.client.post("/api/v1/cases/vessel-screen", json={
            "case": self.market_case(), "edits": {"cargo_mt": "30000"}, "vessel_class": "Ultramax",
        })
        self.assertEqual(response.status_code, 200, response.text)
        screen = response.json()
        self.assertEqual((screen["vessel_class"], screen["status"]), ("Ultramax", "PROVISIONAL"))
        self.assertEqual(Decimal(screen["limit_mt"]), 61000)

    def test_new_indonesian_ports_are_available_at_both_ends(self):
        from freight_desk.sources.route_distance import distance, port_catalog

        names = ("Bahudopi", "Morowali", "Belawan", "Panjang", "Teluk Bayur", "Semarang", "Balikpapan",
                 "Samarinda", "Banjarmasin", "Kumai", "Pontianak", "Kendawangan", "Tarakan", "Berau (Tanjung Redeb)")
        entries = set(port_catalog(ROOT))
        catalog = ROOT / "data/catalogs/ports.json"
        bontang = ("Bontang", "Indonesia")
        for name in names:
            with self.subTest(name=name):
                port = (name, "Indonesia")
                self.assertIn(port, entries)
                out = distance(bontang, port, catalog=catalog)
                back = distance(port, bontang, catalog=catalog)
                self.assertGreater(Decimal(out["value"]), 0)
                self.assertGreater(Decimal(back["value"]), 0)
                self.assertEqual(out["source_status"], "estimated_sea_route")
                if name in ("Samarinda", "Berau (Tanjung Redeb)"):
                    self.assertGreater(Decimal(out["destination_approach_nm"]), 50)
        local = distance(("Bahudopi", "Indonesia"), ("Morowali", "Indonesia"), catalog=catalog)
        self.assertGreater(Decimal(local["value"]), 60)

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
        with patch("freight_desk.api.main.bunker_snapshot", return_value=self.bunker("Singapore")):
            changed = self.client.post("/api/v1/cases/route", json={"case": case, "load": load, "discharge": discharge})
        self.assertEqual(changed.status_code, 200, changed.text)
        routed = changed.json()["case"]
        self.assertEqual(routed["ports"]["load"]["name"], "Kerteh")
        self.assertTrue(1150 < float(routed["distance_nm"]) < 1250)
        response = self.client.post("/api/v1/matrix", json={"case": routed, "family": "Handysize", "origins": [load], "destinations": [discharge]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(float(response.json()[0]["delta"]), 0)

    def test_indonesian_ports_support_distance_in_both_directions(self):
        ports = set(map(tuple, self.client.get("/api/v1/catalog").json()["ports"]))
        case = self.market_case()
        # Pub. 151 lists Palembang–Singapore at 304 NM and Makassar–Singapore at 1,070 NM.
        # Gresik and Tanjung Perak share a Searoute vertex but still have a short approach between them.
        routes = (
            (("Palembang", "Indonesia"), ("Singapore", "Singapore"), 290, 315, "Searoute"),
            (("Makassar", "Indonesia"), ("Singapore", "Singapore"), 1040, 1100, "Searoute"),
            (("Gresik", "Indonesia"), ("Surabaya", "Indonesia"), 4, 9, "Searoute"),
            (("Lhokseumawe", "Indonesia"), ("Bontang", "Indonesia"), 1600, 1750, "Searoute"),
            (("Surabaya", "Indonesia"), ("Makassar", "Indonesia"), Decimal("442.42"), Decimal("442.42"), "BMKG"),
        )
        with patch("freight_desk.api.main.bunker_snapshot", return_value=self.bunker("Singapore")):
            for first, second, minimum, maximum, provider in routes:
                for load, discharge in ((first, second), (second, first)):
                    with self.subTest(load=load, discharge=discharge):
                        self.assertIn(load, ports)
                        self.assertIn(discharge, ports)
                        response = self.client.post("/api/v1/cases/route", json={
                            "case": case, "load": load, "discharge": discharge,
                        })
                        self.assertEqual(response.status_code, 200, response.text)
                        routed = response.json()["case"]
                        source = routed["sources"]["distance_nm"]
                        self.assertTrue(minimum <= Decimal(source["value"]) <= maximum)
                        self.assertEqual(Decimal(routed["distance_nm"]), int(Decimal(source["value"])))
                        self.assertEqual(source["provider"], provider)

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

    def test_laycan_uses_forward_price_in_brief_matrix_and_saved_case(self):
        from tests.unit.test_forward_hire import market

        case = {**self.market_case(), "ffa_market": market()}
        payload = {"case": case, "vessel_class": "Supramax"}
        spot = self.client.post("/api/v1/evaluate", json=payload).json()
        self.assertEqual(spot["forward"]["status"], "spot")
        self.assertIn("Freight berdasarkan FFA", spot["brief"])
        freight_table, hire_table = spot["brief"].split("### Hire Rate berdasarkan FFA")
        self.assertIn("| Bulan | Freight (USD/MT) | Kontrak |", freight_table)
        self.assertIn("| Bulan | Hire Rate (USD/hari) | Kontrak |", hire_table)
        points = spot["forward"]["points"]
        self.assertEqual([point["month"] for point in points], ["2027-01", "2027-02", "2027-03"])
        nominal = spot["result"]["classes"]["Supramax"]["nominal"]
        with localcontext() as ctx:
            ctx.prec = 40
            for point, expected_hire in zip(points, (18600, 17200, 18275), strict=True):
                total = Decimal(nominal["days"]) * expected_hire + Decimal(nominal["voyage_expenses_usd"])
                expected = (total / Decimal(nominal["freight_paying_cargo_mt"])).quantize(
                    Decimal("0.01"), rounding=ROUND_CEILING
                )
                self.assertEqual(Decimal(point["freight_usd_mt"]), expected)
                displayed_freight = format(expected, ".2f").replace(".", ",")
                displayed_hire = f"{expected_hire:,}".replace(",", ".") + ",00"
                self.assertIn(f"| {point['month']} | {displayed_freight} | S10TC", freight_table)
                self.assertIn(f"| {point['month']} | {displayed_hire} | S10TC", hire_table)
        payload["edits"] = {"laycan_on": "2027-03-07"}
        response = self.client.post("/api/v1/evaluate", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        forward = response.json()
        row = forward["result"]["classes"]["Supramax"]["nominal"]
        self.assertEqual(row["forward_hire_quote"]["provider"], "FreightX")
        self.assertEqual(Decimal(row["hire_rate_usd_day"]), Decimal(18275))
        self.assertAlmostEqual(float(row["hire_usd"]), float(row["days"]) * 18275)
        self.assertEqual(forward["forward"]["points"], points)
        self.assertEqual(forward["forward"]["points"][-1]["freight_usd_mt"], row["minimum_offer_usd_mt"])
        frozen = forward["case"]
        load, discharge = ([frozen["ports"][side]["name"], frozen["ports"][side]["country"]]
                           for side in ("load", "discharge"))
        matrix = self.client.post("/api/v1/matrix", json={
            "case": frozen, "origins": [load], "destinations": [discharge], "family": "Supramax",
        }).json()[0]["scenario"]
        self.assertEqual(matrix["forward_hire_quote"], row["forward_hire_quote"])
        imported = self.client.post("/api/v1/cases/import", content=export_case(frozen)).json()["case"]
        replay = self.client.post("/api/v1/evaluate", json={"case": imported, "vessel_class": "Supramax"}).json()
        self.assertEqual(replay["result"]["classes"], forward["result"]["classes"])
        self.assertEqual(replay["result"]["input_sha256"], forward["result"]["input_sha256"])
        del case["ffa_market"]["freightx"]["series"]["S10TC"]["2027-03"]
        unavailable = self.client.post("/api/v1/evaluate", json=payload).json()
        self.assertEqual(unavailable["result"]["recommendation"]["reasons"], ["FFA_MONTH_UNAVAILABLE"])
        self.assertIsNone(unavailable["result"]["classes"]["Supramax"]["nominal"].get("minimum_offer_usd_mt"))
        spot_without_march = self.client.post("/api/v1/evaluate", json={"case": case, "vessel_class": "Supramax"}).json()
        self.assertEqual(spot_without_march["forward"]["points"][-1], {"month": "2027-03"})

    def test_extended_horizon_repricings_drive_brief_and_laycan(self):
        from tests.unit.test_forward_hire import extended_market

        case = {**self.market_case(), "ffa_market": extended_market()}
        response = self.client.post("/api/v1/evaluate", json={
            "case": case, "vessel_class": "Supramax", "edits": {"laycan_on": "2027-05-20"},
        })
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        forward = data["forward"]
        self.assertEqual(forward["selected"]["contract_period"], "2027-Q2")
        nominal = data["result"]["classes"]["Supramax"]["nominal"]
        may = forward["points"][4]
        self.assertEqual(nominal["hire_rate_usd_day"], "18100")
        self.assertEqual(may["freight_usd_mt"], nominal["minimum_offer_usd_mt"])
        self.assertEqual(may["freight_usd_mt"], forward["points"][5]["freight_usd_mt"])
        self.assertIn("18.000,00–18.200,00", data["brief"])
        with localcontext() as ctx:
            ctx.prec = 40
            for side in ("low", "high"):
                bound = may["range"][side]
                total = Decimal(nominal["days"]) * Decimal(bound["usd_day"]) + Decimal(nominal["voyage_expenses_usd"])
                expected = (total / Decimal(nominal["freight_paying_cargo_mt"])).quantize(
                    Decimal("0.01"), rounding=ROUND_CEILING
                )
                self.assertEqual(Decimal(bound["freight_usd_mt"]), expected)

    def test_market_refresh_attempts_all_forward_feeds_again(self):
        from tests.unit.test_forward_hire import extended_market, NOW

        forward = extended_market()
        freightx = {**self.freightx, "ffa_curve": forward["freightx"]}
        with patch("freight_desk.api.main.datetime", wraps=datetime) as clock, patch(
                "freight_desk.api.main.bunker_snapshot", return_value=self.bunker("Singapore")), patch(
                "freight_desk.api.main.fearnpulse_snapshot", return_value=(None, True)), patch(
                "freight_desk.api.main.baltic_status", return_value={"status": "verified"}), patch(
                "freight_desk.api.main.refresh_report", side_effect=[freightx, self.freightx]) as fx, patch(
                "freight_desk.api.main.refresh_ifchor", side_effect=[forward["ifchor"], None]) as ifchor, patch(
                "freight_desk.api.main.fetch_braemar", side_effect=[forward["braemar"], None]) as braemar:
            clock.now.return_value = NOW
            case = {**self.market_case(), "laycan_on": "2027-02-07"}
            for cached in (False, True):
                response = self.client.post("/api/v1/cases/refresh-market", json={"case": case})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                data = response.json()
                self.assertEqual(data["forward"]["Supramax"]["selected"]["usd_day"], "17200")
                self.assertEqual(data["forward"]["Supramax"]["selected"]["cached"], cached)
                self.assertEqual(data["forward"]["Supramax"]["source_status"]["braemar"], "cached" if cached else "fetched")
                case = data["case"]
        self.assertEqual(fx.call_args_list, [call(ROOT), call(ROOT)])
        self.assertEqual(ifchor.call_args_list, [call(ROOT, NOW), call(ROOT, NOW)])
        self.assertEqual(braemar.call_args_list, [call(NOW), call(NOW)])

    def test_route_reprices_bunker_and_hire_and_preserves_manual_inputs(self):
        barranquilla = ["Barranquilla", "Colombia"]
        jorf = ["Jorf Lasfar", "Morocco"]
        with patch("freight_desk.api.main.fetch_prices", side_effect=self.bunker) as fetch, patch(
                "freight_desk.api.main.read_prices", return_value=None), patch(
                "freight_desk.api.main.save_prices"):
            response = self.client.post("/api/v1/cases/route", json={
                "case": self.market_case(), "load": barranquilla, "discharge": jorf,
            })
            self.assertEqual(response.status_code, 200, response.text)
            case = response.json()["case"]
            self.assertEqual(case["fuel"]["VLSFO"]["value"], "734.5")
            self.assertEqual(case["fuel"]["LSMGO"]["value"], "1159.5")
            self.assertEqual(case["fuel"]["VLSFO"]["source_reference"], market_url("Houston"))
            self.assertEqual(case["profiles"]["Handysize"]["hire_usd_day"], "19761")
            self.assertEqual(case["profiles"]["Supramax"]["hire_usd_day"], "22977")
            self.assertEqual(case["sources"]["profiles.Handysize.hire_usd_day"]["scope"], "class_average")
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
        self.assertEqual(case["profiles"]["Supramax"]["hire_usd_day"], "22977")
        self.assertEqual(case["sources"]["profiles.Supramax.hire_usd_day"]["scope"], "class_proxy")

    def test_route_fetch_failure_does_not_use_prior_market_prices(self):
        with patch("freight_desk.api.main.fetch_prices", side_effect=OSError), patch(
                "freight_desk.api.main.read_prices", return_value=None) as read:
            response = self.client.post("/api/v1/cases/route", json={
                "case": self.market_case(), "load": ["Barranquilla", "Colombia"], "discharge": ["Jorf Lasfar", "Morocco"],
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(read.call_args.args[1], "Houston")
        fuel = response.json()["case"]["fuel"]["LSMGO"]
        self.assertEqual(fuel["market"], "Houston")
        self.assertEqual(fuel["snapshot_status"], "unavailable")
        self.assertIsNone(fuel["value"])

    def test_port_change_selects_verified_spot_before_composite(self):
        case = self.market_case()
        with patch("freight_desk.api.main.bunker_snapshot", return_value=self.bunker("Singapore")):
            def change(discharge, edits=None):
                response = self.client.post("/api/v1/cases/route", json={
                    "case": case, "load": ["Bontang", "Indonesia"], "discharge": discharge, "edits": edits or {},
                })
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()["case"]

            case = change(["Zhanjiang", "China"])
            path = "profiles.Supramax.hire_usd_day"
            self.assertEqual(case["sources"][path]["benchmark_code"], "S11TC")
            self.assertEqual(case["profiles"]["Supramax"]["hire_usd_day"], "22977")
            self.assertEqual(case["sources"]["profiles.Handysize.hire_usd_day"]["benchmark_code"], "HS5_38")
            self.assertEqual(change(["Hai Phong", "Vietnam"])["sources"][path]["benchmark_code"], "S11TC")
            self.assertEqual(change(["Haldia", "India"])["sources"][path]["benchmark_code"], "S8_63")
            self.assertEqual(change(["Haldia", "India"], {path: "22977"})["sources"][path]["status"], "manual_override")

    def test_parse_freightx_spot_only_and_cache_on_error(self):
        html = """<h2>Baltic Exchange | 1 December 2026</h2><script>const routes={
            "Handysize":[["HS7TC","Average","38,200 DWT",19761,0]],
            "Supramax":[["S8_63","Indonesia–EC India","63,500 DWT",25793,0],
                        ["S11TC","Average","63,500 DWT",22977,0]]};</script>
            <h2>FFA Forward Curves | 1 December 2026</h2><table><tr><td>S10TC</td><td>20650</td></tr></table>"""
        fetched = datetime(2026, 12, 2, tzinfo=timezone.utc)
        snapshot = parse_report(html, fetched)
        self.assertEqual(snapshot["observed_on"], "2026-12-01")
        self.assertEqual(snapshot["source_url"], REPORT_URL)
        self.assertEqual(snapshot["series"]["S8_63"]["value"], "25793")
        self.assertNotIn("S10TC", snapshot["series"])
        with self.assertRaises(ValueError):
            parse_report(html.replace("63,500 DWT", "63,500 MT"), fetched)
        with patch("freight_desk.sources.freightx.fetch_report", side_effect=[snapshot, OSError]), patch(
                "freight_desk.sources.freightx.latest_report", side_effect=[None, snapshot]), patch(
                "freight_desk.sources.freightx._save") as save:
            self.assertEqual(refresh_report(ROOT), snapshot)
            self.assertEqual(refresh_report(ROOT), snapshot)
            save.assert_called_once_with(ROOT / "runtime/freightx/tc-rates_latest.json", snapshot)

    def test_default_falls_back_when_market_sources_are_unavailable(self):
        with patch("freight_desk.api.main.fetch_snapshot", side_effect=OSError), patch(
                "freight_desk.api.main.verify_benchmarks", side_effect=OSError), patch(
                "freight_desk.api.main.fetch_prices", side_effect=OSError), patch(
                "freight_desk.api.main.read_prices", return_value=None):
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
        from freight_desk.sources.shipandbunker import URL
        first = {"provider": "Ship & Bunker", "url": URL, "observed_on": "2026-11-26",
                 "fetched_at": "2026-11-26T08:00:00+00:00", "prices": {"VLSFO": "811.50", "LSMGO": "1077.50"}}
        second = {**first, "observed_on": "2026-11-27", "fetched_at": "2026-11-27T08:00:00+00:00",
                  "prices": {"VLSFO": "831.50", "LSMGO": "1090.00"}}
        with patch("freight_desk.api.main.fetch_snapshot", side_effect=OSError), patch(
                "freight_desk.api.main.verify_benchmarks", side_effect=OSError), patch(
                "freight_desk.api.main.fetch_prices", side_effect=[first, second, OSError]) as fetch, patch(
                "freight_desk.api.main.read_prices", side_effect=[None, first, second]), patch(
                "freight_desk.api.main.save_prices"):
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
        with patch("freight_desk.api.main.bunker_snapshot", return_value=bunker) as fetch, patch(
                "freight_desk.api.main.fearnpulse_snapshot", return_value=(fearnpulse, False)), patch(
                "freight_desk.api.main.baltic_status", return_value={"status": "verified"}), patch(
                "freight_desk.api.main.default_case") as defaults:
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
        with patch("freight_desk.api.main.bunker_snapshot", return_value={"market": "Singapore"}), patch(
                "freight_desk.api.main.fearnpulse_snapshot", return_value=(None, True)), patch(
                "freight_desk.api.main.baltic_status", return_value={"status": "unavailable"}):
            response = self.client.post("/api/v1/cases/refresh-market", json={"case": case})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertTrue(result["market_fallback"])
        self.assertFalse(result["prices_changed"])
        self.assertEqual(result["case"]["fuel"]["VLSFO"]["value"], "831.5")
        self.assertEqual(result["case"]["fuel"]["VLSFO"]["snapshot_status"], "cached")
