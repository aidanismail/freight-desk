from copy import deepcopy
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from pilog_cfr_dss.api.main import bunker_snapshot, create_app
from pilog_cfr_dss.application.freight_desk import default_case, export_case, gas_profiles
from pilog_cfr_dss.sources.shipandbunker import read_prices
from tests.unit.test_ammonia import GOLDEN, ROOT, draft, golden


class AmmoniaApiTests(TestCase):
    def setUp(self):
        self.client = TestClient(create_app())
        self.enterContext(patch("pilog_cfr_dss.api.main.latest_report", return_value=None))
        self.enterContext(patch("pilog_cfr_dss.api.main.bunker_snapshot", return_value=None))

    def post(self, path, payload):
        response = self.client.post("/api/v1" + path, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_evaluation_report_and_package(self):
        first = self.post("/evaluate", {"case": draft(), "edits": GOLDEN["edits"]})
        result, case, brief = first["result"], first["case"], first["brief"]
        self.assertEqual(result["formula_version"], "FD.5")
        self.assertEqual(result["classes"]["SR"]["nominal"]["minimum_offer_usd_mt"], "112.92")
        self.assertEqual(result["recommendation"]["status"], "PROVISIONAL")
        self.assertEqual(case["gas"]["density_mt_m3"], "0.6814")
        for fragment in ("0,68 MT/m³", "112,92", "Ballast kembali", "Synthetic fixture", "2026-12-03", "Estimasi awal"):
            self.assertIn(fragment, brief)
        for fragment in ("## Dampak tarif jual", "Pendapatan freight (USD)", "Surplus / defisit (USD)", "TCE (USD/hari)"):
            self.assertIn(fragment, brief)
        self.assertIn("SHINC", brief)
        ref = case["sources"]["profiles.SR.hire_usd_day"]
        self.assertEqual((ref["source"], ref["observed_on"], ref["unit"]), ("Synthetic fixture", "2026-12-03", "USD/day"))
        packet = self.post("/cases/export", {"case": case})
        imported = self.client.post("/api/v1/cases/import", content=export_case(case))
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertEqual(imported.json()["case"], packet["case"])
        second = self.post("/evaluate", {"case": imported.json()["case"]})
        self.assertEqual(second["result"]["input_sha256"], result["input_sha256"])
        self.assertEqual(second["result"]["classes"], result["classes"])

    def test_switch_filters_input_and_preserves_separate_drafts(self):
        dry = default_case(ROOT, {"tc_rates": {}, "bunkers": {}, "fetched_at": None}, {})
        dry["ports"]["load"]["port_da_usd"] = "77123"
        to_gas = self.post("/cases/commodity", {"case": dry, "edits": {"commodity": "ammonia"}})["case"]
        for side in ("load", "discharge"):
            gas_port = to_gas["ports"][side]
            self.assertEqual(gas_port["transfer_value"], dry["ports"][side]["rate_mt_day"])
            for key in ("terms", "time_basis", "time_margin_percent", "waiting_days", "allowance_days", "calendar"):
                self.assertEqual(gas_port[key], dry["ports"][side][key])
            self.assertEqual(gas_port["port_da_usd"], "100000")
            self.assertEqual(to_gas["sources"][f"ports.{side}.port_da_usd"]["status"], "default_assumption")
        self.assertNotIn("stowage_factor_m3_mt", to_gas)
        self.assertEqual(to_gas["cargo_mt"], "3000")
        self.assertEqual(to_gas["profiles"]["Handy SR"]["hire_usd_day"], "32667")
        self.assertEqual(to_gas["profiles"]["Handy SR"]["dwt_mt"], "16922")
        self.assertEqual(to_gas["profiles"]["Handy SR"]["speed_knots"], "16.0")
        self.assertEqual(to_gas["profile_source"]["vessels"]["Handy SR"], "MT Nashwan")
        to_dry = self.post("/cases/commodity", {"case": to_gas, "edits": {
            "commodity": "urea_granular", "ports.load.transfer_value": "3000", "ports.load.port_da_usd": "12.34"
        }})["case"]
        self.assertEqual(to_dry["ports"]["load"]["port_da_usd"], "77123")
        self.assertNotIn("gas", to_dry)
        restored = self.post("/cases/commodity", {"case": to_dry, "edits": {"commodity": "ammonia"}})["case"]
        self.assertEqual(restored["ports"]["load"]["port_da_usd"], "12.34")
        self.assertEqual(restored["ports"]["load"]["transfer_value"], "3000")
        for edit in ("stowage_factor_m3_mt", "profiles.Supramax.hire_usd_day", "gas.density_mt_m3"):
            result = self.client.post("/api/v1/evaluate", json={"case": restored, "edits": {edit: "10"}})
            self.assertEqual(result.status_code, 422, edit)

    def test_matrix_does_not_inherit_terminal_or_independent_return_leg(self):
        case = golden()
        load, discharge = ([case["ports"][side]["name"], case["ports"][side]["country"]]
                           for side in ("load", "discharge"))
        alternate = ["Hai Phong", "Vietnam"]
        with patch("pilog_cfr_dss.application.freight_desk.update_route") as route:
            def assign_new_distance(derived, _root):
                derived["distance_nm"] = "1300"
                self.assertIsNone(derived["ports"]["discharge"]["port_da_usd"])
                self.assertIsNone(derived["ports"]["discharge"]["transfer_value"])
                self.assertIsNone(derived["gas"]["return"]["distance_nm"])
            route.side_effect = assign_new_distance
            matrix = self.post("/matrix", {"case": case, "origins": [load], "destinations": [discharge, alternate], "family": "SR"})
            changed = self.post("/cases/route", {"case": case, "load": load, "discharge": alternate})["case"]
        self.assertEqual(matrix[0]["scenario"]["minimum_offer_usd_mt"], "112.92")
        self.assertFalse(matrix[0]["comparable"])
        self.assertIsNone(matrix[0]["indication_delta"])
        self.assertIsNone(matrix[1]["rate"])
        self.assertIsNone(matrix[1]["delta"])
        self.assertEqual(changed["ports"]["load"]["port_da_usd"], "20000")
        self.assertEqual(changed["ports"]["discharge"]["compatibility"], "unverified")
        self.assertEqual(changed["ports"]["discharge"]["port_da_usd"], "100000")
        self.assertEqual(changed["ports"]["discharge"]["time_margin_percent"], "25")
        self.assertEqual(changed["gas"]["return"]["distance_basis"], "independent")

    def test_legacy_upgrade_creates_new_id_and_keeps_original_inputs(self):
        current = golden()
        dry = current["vessel_drafts"]["dry"]["operations"]
        profiles, sources, reference = gas_profiles(ROOT)
        profiles["SR"].update(hire_usd_day="16000", bunkers_allowance_mt="300", constants_allowance_mt="200")
        legacy = {**current, "formula_version": "FD.4", "profiles": profiles, "ports": deepcopy(dry["ports"]),
                  "profile_source": reference, "sources": sources}
        legacy.pop("gas")
        before = self.post("/evaluate", {"case": legacy})
        upgrade = self.post("/cases/upgrade-ammonia", {"case": legacy})["case"]
        self.assertNotEqual(upgrade["case_id"], legacy["case_id"])
        self.assertEqual(upgrade["gas"]["density_mt_m3"], "0.6814")
        self.assertEqual(upgrade["sources"]["formula_version"]["original"], legacy["case_id"])
        self.assertEqual(upgrade["profiles"]["SR"]["hire_usd_day"], "16000")
        self.assertEqual(upgrade["ports"]["load"]["port_da_usd"], "100000")
        after = self.post("/evaluate", {"case": legacy})
        self.assertEqual(after["result"]["classes"], before["result"]["classes"])
        self.assertEqual(after["result"]["input_sha256"], before["result"]["input_sha256"])

    def test_matrix_can_price_an_alternative_with_its_own_verified_inputs(self):
        case = golden()
        compatibility = {"compatibility": "verified", "compatibility_reference": "Synthetic verification",
                         "compatibility_observed_on": "2026-12-03"}
        case["profiles"]["SR"].update(**compatibility, retained_heel_mt="0", documented_limit_basis="net",
                                      tank_basis_reference="Synthetic tank basis", dwcc_mt="4700",
                                      weight_condition="Synthetic load condition")
        for port in case["ports"].values():
            port.update(**compatibility, terminal_reference="Synthetic terminal data", draft_cargo_limit_mt="4000")
        load, discharge = ([case["ports"][side]["name"], case["ports"][side]["country"]]
                           for side in ("load", "discharge"))
        alternate = ["Hai Phong", "Vietnam"]
        documented = dict(compatibility, terminal_reference="Synthetic alternative terminal", draft_cargo_limit_mt="4000",
                          transfer_method="mt_day", transfer_value="1500", port_da_usd="12000")
        with patch("pilog_cfr_dss.application.freight_desk.update_route",
                   side_effect=lambda derived, _: derived.update(distance_nm="1650")):
            rows = self.post("/matrix", {"case": case, "origins": [load], "destinations": [discharge, alternate],
                "family": "SR", "port_overrides": [["discharge", *alternate, documented]],
                "leg_overrides": [[load, alternate, {"return": "800"}]]})
        self.assertTrue(all(row["comparable"] for row in rows))
        self.assertEqual(rows[0]["scenario"]["minimum_offer_usd_mt"], "112.92")
        self.assertEqual(rows[1]["scenario"]["legs"]["return"]["distance_nm"], "800")
        self.assertEqual(rows[1]["scenario"]["port_da_usd"], "32000")
        self.assertIsNotNone(rows[1]["indication_delta"])

    def test_dry_benchmark_cannot_substitute_for_missing_gas_hire(self):
        case = golden()
        case["sources"]["profiles.SR.hire_usd_day"] = {"provider": "FreightX", "status": "market_benchmark"}
        result = self.post("/evaluate", {"case": case})["result"]
        self.assertEqual(result["classes"]["SR"]["nominal"]["error"], "INCOMPATIBLE_GAS_HIRE_BENCHMARK")
        self.assertIsNone(result["classes"]["SR"]["nominal"]["minimum_offer_usd_mt"])
        screened = self.post("/cases/vessel-screen", {"case": case, "edits": {"cargo_mt": "15100"}})
        self.assertEqual(Decimal(screened["candidates"]["Handy SR"]["limit_mt"]), Decimal("15091.089610380"))
        self.assertEqual(screened["candidates"]["Handy SR"]["status"], "CAPACITY_FAIL")

    def test_simplified_form_prices_with_numeric_inputs_and_labels_unconfirmed_quote(self):
        case = draft()
        edits = {key: val for key, val in GOLDEN["edits"].items() if key not in {
            "profiles.SR.hire_source", "profiles.SR.hire_observed_on", "profiles.SR.port_fuel_basis",
            "ports.load.transfer_method", "ports.discharge.transfer_method",
        }}
        result = self.post("/evaluate", {"case": case, "edits": edits})
        row = result["result"]["classes"]["SR"]["nominal"]
        self.assertEqual(row["minimum_offer_usd_mt"], "112.92")
        self.assertEqual(row["status"], "PROVISIONAL")
        self.assertIn("HIRE_QUOTATION", row["unverified_operations"])
        self.assertIsNone(result["case"]["profiles"]["SR"]["hire_observed_on"])

    def test_initial_gas_defaults_price_each_class_and_keep_market_provenance(self):
        def packaged_only(path, market):
            return None if "runtime" in path.parts else read_prices(path, market)

        with patch("pilog_cfr_dss.api.main.bunker_snapshot", wraps=bunker_snapshot), patch(
                "pilog_cfr_dss.api.main.fetch_prices", side_effect=OSError), patch(
                "pilog_cfr_dss.api.main.read_prices", side_effect=packaged_only), patch(
                "pilog_cfr_dss.api.main.fearnpulse_snapshot", return_value=(None, True)), patch(
                "pilog_cfr_dss.api.main.baltic_status", return_value={"status": "unavailable"}), patch(
                "pilog_cfr_dss.api.main.refresh_report", return_value=None):
            dry = self.client.get("/api/v1/cases/default")
        self.assertEqual(dry.status_code, 200, dry.text)
        case = self.post("/cases/commodity", {"case": dry.json()["case"], "edits": {"commodity": "ammonia"}})["case"]
        self.assertEqual(case["cargo_mt"], "3000")
        self.assertEqual(case["fuel"]["VLSFO"]["snapshot_status"], "cached")
        self.assertEqual(Decimal(case["fuel"]["VLSFO"]["value"]), Decimal("830.50"))
        self.assertEqual(Decimal(case["fuel"]["LSMGO"]["value"]), Decimal("1073.50"))
        for quantity, family, hire in (("3000", "SR", "19667"), ("5000", "Handy SR", "32667")):
            edits = {} if family == "SR" else {"cargo_mt": quantity}
            calculated = self.post("/evaluate", {"case": case, "edits": edits})
            row = calculated["result"]["classes"][family]["nominal"]
            self.assertIsNotNone(row["minimum_offer_usd_mt"])
            self.assertIsNone(row["commercial"])
            self.assertIn("## Dampak tarif jual", calculated["brief"])
            self.assertIn("Isi tarif jual", calculated["brief"])
            self.assertNotIn("TCE (USD/hari)", calculated["brief"])
            self.assertEqual(row["hire_rate_usd_day"], hire)
            self.assertIn("HIRE_MARKET_PROXY", row["unverified_operations"])
            source = calculated["case"]["sources"][f"profiles.{family}.hire_usd_day"]
            self.assertEqual((source["observed_on"], source["days_per_month"]), ("2026-12-02", 30))

    def test_saved_gas_defaults_make_a_copy_and_keep_confirmed_inputs(self):
        old = draft()
        profiles, sources, reference = gas_profiles(ROOT, current=True, planning=False)
        old.update(profiles=profiles, profile_source=reference, cargo_mt="5000")
        old["sources"].update(sources)
        old["ports"]["load"].update(transfer_value="7000", port_da_usd=None)
        old["ports"]["discharge"].update(transfer_value=None, port_da_usd="44000", draft_limit_m="7.50")
        preserved = self.client.post("/api/v1/cases/import", content=export_case(old)).json()["case"]
        self.assertEqual(preserved["profiles"]["Handy SR"]["tank_m3"], "22000")
        copy = self.post("/cases/upgrade-ammonia", {"case": preserved})["case"]
        self.assertNotEqual(copy["case_id"], preserved["case_id"])
        self.assertEqual(copy["profile_source"]["vessels"]["Handy SR"], "MT Nashwan")
        handy = copy["profiles"]["Handy SR"]
        self.assertEqual((handy["tank_m3"], handy["ballast_speed_knots"], handy["hire_usd_day"]),
                         ("22599.165", "16.25", "32667"))
        self.assertIsNone(handy["dwcc_mt"])
        self.assertEqual(copy["ports"]["load"]["transfer_value"], "7000")
        self.assertEqual(copy["ports"]["load"]["port_da_usd"], "100000")
        self.assertEqual(copy["ports"]["discharge"]["transfer_value"], "5000")
        self.assertEqual(copy["ports"]["discharge"]["port_da_usd"], "44000")
        self.assertEqual(copy["ports"]["discharge"]["draft_limit_m"], "7.50")

        changed = self.post("/cases/upgrade-ammonia", {"case": preserved, "edits": {
            "profiles.Handy SR.hire_usd_day": "30000"
        }})["case"]
        self.assertEqual(changed["profile_source"]["vessels"]["Handy SR"], "Navigator Yauza")
        self.assertEqual(changed["profiles"]["Handy SR"]["hire_usd_day"], "30000")
        self.assertIsNone(changed["profiles"]["Handy SR"]["ballast_speed_knots"])

    def test_port_terms_margin_wait_and_fees_update_gas_freight(self):
        case = golden()
        nominal = self.post("/evaluate", {"case": case})["result"]["classes"]["SR"]["nominal"]
        changed = self.post("/evaluate", {"case": case, "edits": {
            "ports.load.terms": "SHEX0", "ports.load.time_margin_percent": "25",
            "ports.load.waiting_days": "0.25", "ports.load.port_da_usd": "23000",
        }})["result"]["classes"]["SR"]["nominal"]
        self.assertEqual(Decimal(changed["port_times"]["load"]["operation_days"]), Decimal("1.458375"))
        self.assertEqual(Decimal(changed["days"]) - Decimal(nominal["days"]), Decimal("0.708375"))
        self.assertEqual(Decimal(changed["port_da_usd"]), Decimal("43000"))
        self.assertGreater(Decimal(changed["minimum_offer_usd_mt"]), Decimal(nominal["minimum_offer_usd_mt"]))

    def test_new_calendar_mode_and_older_case_replay(self):
        case = golden()
        for port in case["ports"].values():
            for key in ("terms", "time_basis", "time_margin_percent"):
                port.pop(key)
        original = self.post("/evaluate", {"case": case})["result"]["classes"]["SR"]["nominal"]
        self.assertEqual(original["minimum_offer_usd_mt"], "112.92")
        changed = self.post("/evaluate", {"case": case, "edits": {
            "ports.load.terms": "SHINC", "ports.load.time_basis": "calendar",
            "ports.load.transfer_value": "6000", "ports.load.calendar": {
                "timezone": "UTC", "holidays": [], "windows": {"3": [[360, 1440]]},
            },
        }})["result"]["classes"]["SR"]["nominal"]
        self.assertEqual(Decimal(changed["port_times"]["load"]["operation_days"]), Decimal("0.75"))
        codes = [line["activity_code"] for line in changed["ledger"]]
        self.assertIn("load_calendar_idle", codes)

    def test_optional_port_inputs_can_be_cleared_without_blocking_estimate(self):
        response = self.post("/evaluate", {"case": golden(), "edits": {
            "ports.load.time_margin_percent": None, "ports.load.waiting_days": None,
            "ports.load.allowance_days": None, "ports.load.draft_cargo_limit_mt": None,
        }})
        row = response["result"]["classes"]["SR"]["nominal"]
        self.assertEqual(row["status"], "PROVISIONAL")
        self.assertEqual(Decimal(row["port_times"]["load"]["margin_days"]), Decimal(0))
        self.assertIn("DRAFT_LOAD", row["capacity"]["unverified_checks"])
        self.assertIsNotNone(row["minimum_offer_usd_mt"])

    def test_gas_port_draft_uses_cargo_limit_for_the_entered_draft(self):
        case = golden()
        case["ports"]["load"].update(draft_limit_m="7.40", draft_cargo_limit_mt="2800")

        def evaluate(edits):
            result = self.post("/evaluate", {"case": case, "edits": edits, "vessel_class": "SR"})
            return result["result"]["classes"]["SR"]["nominal"], result["case"]

        same_draft = {"ports.load.draft_limit_m": "7.4"}
        same = self.post("/cases/vessel-screen", {"case": case, "edits": same_draft, "vessel_class": "SR"})
        self.assertEqual(same["status"], "CAPACITY_FAIL")
        self.assertEqual(same["candidates"]["SR"]["binding"], "DRAFT_LOAD")
        rejected = self.client.post("/api/v1/evaluate", json={"case": case, "edits": same_draft, "vessel_class": "SR"})
        self.assertEqual(rejected.status_code, 422, rejected.text)

        changed, changed_case = evaluate({"ports.load.draft_limit_m": "7.8"})
        self.assertIsNone(changed_case["ports"]["load"]["draft_cargo_limit_mt"])
        self.assertIn("DRAFT_LOAD", changed["capacity"]["unverified_checks"])
        self.assertIsNotNone(changed["minimum_offer_usd_mt"])

        paired = self.post("/cases/vessel-screen", {"case": case, "vessel_class": "SR", "edits": {
            "ports.load.draft_cargo_limit_mt": "2950", "ports.load.draft_limit_m": "7.8",
        }})
        self.assertEqual(paired["status"], "CAPACITY_FAIL")
        self.assertEqual(paired["limit_mt"], "2950")
