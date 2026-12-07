from copy import deepcopy
from decimal import Decimal as D
from unittest import TestCase

from pilog_cfr_dss.calculations.capacity import draft_capacity_scope
from pilog_cfr_dss.calculations.freight_desk import calculate, capacity_screen, summarize
from pilog_cfr_dss.models.freight_desk import CAPACITY_POLICY
from tests.unit.test_ammonia import golden
from tests.unit.test_freight_desk import example


class CapacityPolicyTests(TestCase):
    def bulk(self):
        case = example()
        case["capacity_policy"] = CAPACITY_POLICY
        case["formula_version"] = "FD.4"
        case["stowage_factor_m3_mt"] = "1.315"
        case["profiles"]["Handysize"].update(
            dwt_mt="38200", grain_m3="47125", bunkers_allowance_mt="1700", constants_allowance_mt="500",
            summer_draft_m="10.538", tpc_mt_cm="49",
        )
        return case

    def gas(self):
        return {**golden(), "capacity_policy": CAPACITY_POLICY}

    def test_bulk_volume_weight_and_payable_are_independent(self):
        case = self.bulk()
        row = capacity_screen(case, "Handysize", D(30000))
        self.assertEqual(row["constraints"]["VOLUME"], D(47125) / D("1.315"))
        self.assertEqual(row["constraints"]["WEIGHT"], D(36000))
        self.assertEqual(row["volume_required_m3"], D(39450))
        self.assertEqual(row["binding"], "VOLUME")
        self.assertEqual(row["cargo_headroom_mt"], D(47125) / D("1.315") - 30000)
        self.assertEqual(row["status"], "PROVISIONAL")
        ledger = [{"days": D(10), "hire_usd": D(300000), "bunker_usd": D(400000),
                   "port_da_usd": D(200000), "other_usd": D(0)}]
        out = summarize({"cargo_mt": D(30000)}, ledger, D(30000), case, D(30000), D(7), {}, {}, D(0))
        self.assertEqual((out["freight_usd_mt"], out["freight_paying_cargo_mt"]), (D(30), D(30000)))

    def test_bulk_direct_dwcc_replaces_aggregate_and_gross_is_only_upper_bound(self):
        case = self.bulk()
        profile = case["profiles"]["Handysize"]
        for value in ("-1", "NaN", "Infinity"):
            profile["constants_allowance_mt"] = value
            self.assertEqual(capacity_screen(case, "Handysize", D(30000))["status"], "INPUT_ERROR")
        profile["constants_allowance_mt"] = None
        row = capacity_screen(case, "Handysize", D(30000))
        self.assertIsNone(row["constraints"]["WEIGHT"])
        self.assertEqual(row["constraints"]["GROSS_DWT"], D(38200))
        profile["dwcc_mt"] = "31000"
        self.assertEqual(capacity_screen(case, "Handysize", D(30000))["error"], "CHOOSE_DWCC_OR_ALLOWANCE")
        profile["bunkers_allowance_mt"] = None
        self.assertEqual(capacity_screen(case, "Handysize", D(30000))["limit_mt"], D(31000))
        profile["dwcc_mt"] = "40000"
        self.assertEqual(capacity_screen(case, "Handysize", D(30000))["error"], "INVALID_DWCC")

    def test_drafts_independent_and_document_match_is_scoped(self):
        case = self.bulk()
        profile = case["profiles"]["Handysize"]
        case["ports"]["load"]["draft_limit_m"] = "10.0"
        case["ports"]["discharge"]["draft_limit_m"] = "10.3"
        row = capacity_screen(case, "Handysize", D(30000))
        self.assertEqual(row["constraints"]["DRAFT_LOAD"], D("33363.8"))
        self.assertEqual(row["constraints"]["DRAFT_DISCHARGE"], D("34833.8"))
        self.assertEqual(row["binding"], "DRAFT_LOAD")
        profile["draft_cargo_limits"] = {"discharge": {
            "limit_mt": "32000", "scope": draft_capacity_scope(case, "Handysize", "discharge"),
            "evidence": {"status": "owner_confirmed", "source": "Synthetic hydrostatics", "observed_on": "2026-12-07",
                         "condition": "discharge_arrival"},
        }}
        self.assertEqual(capacity_screen(case, "Handysize", D(30000))["limit_mt"], D(32000))
        case["ports"]["load"]["name"] = "Different terminal"
        case["ports"]["load"]["draft_limit_m"] = "12"
        case["ports"]["discharge"]["draft_limit_m"] = None
        row = capacity_screen(case, "Handysize", D(30000))
        self.assertEqual(row["constraints"]["DRAFT_LOAD"], D(36000))
        self.assertIsNone(row["constraints"]["DRAFT_DISCHARGE"])
        profile["tpc_mt_cm"] = None
        self.assertIsNone(capacity_screen(case, "Handysize", D(30000))["constraints"]["DRAFT_LOAD"])
        case["ports"]["load"]["draft_limit_m"] = "-1"
        self.assertEqual(capacity_screen(case, "Handysize", D(30000))["status"], "INPUT_ERROR")
        case["ports"]["load"]["draft_limit_m"] = "0.1"
        profile["tpc_mt_cm"] = "49"
        row = capacity_screen(case, "Handysize", D(30000))
        self.assertEqual((row["limit_mt"], row["status"]), (D(0), "CAPACITY_FAIL"))

    def test_gas_heel_and_documented_limit_bases(self):
        case = self.gas()
        gas = case["profiles"]["SR"]
        gas.update(retained_heel_mt="100", documented_limit_basis="gross_with_heel",
                   dwt_mt="6175", non_cargo_allowance_mt="1900", dwcc_mt=None)
        row = capacity_screen(case, "SR", D(3000))
        self.assertEqual(row["constraints"]["VOLUME"], D("3678.07367756"))
        self.assertEqual(row["constraints"]["DOCUMENTED_CARGO_LIMIT"], D("3678.073"))
        self.assertEqual(row["constraints"]["WEIGHT"], D(4275))
        self.assertEqual(row["total_usable_utilisation_pct"].quantize(D(".000001")),
                         (100 * (D(3100) / D(".6814")) / D("5544.5754")).quantize(D(".000001")))
        self.assertLess(row["new_cargo_usable_utilisation_pct"], row["total_usable_utilisation_pct"])
        gas["documented_limit_basis"] = "net"
        self.assertEqual(capacity_screen(case, "SR", D(3000))["constraints"]["DOCUMENTED_CARGO_LIMIT"], D("3778.073"))
        gas["retained_heel_mt"] = "0"
        row = capacity_screen(case, "SR", D(4000))
        self.assertEqual(row["new_cargo_usable_utilisation_pct"], row["total_usable_utilisation_pct"])
        self.assertGreater(row["total_usable_utilisation_pct"], 100)
        gas["retained_heel_mt"] = None
        row = capacity_screen(case, "SR", D(3000))
        self.assertIsNone(row["total_usable_utilisation_pct"])
        self.assertIn("HEEL", row["unverified_checks"])

    def test_ammonia_provenance_document_only_and_usable_tank(self):
        case = self.gas()
        gas = case["profiles"]["SR"]
        gas.update(tank_volume_basis="usable", tank_basis_reference="Form C", tank_m3="5657.730")
        case["ports"]["load"]["draft_limit_m"] = "7.5"
        row = capacity_screen(case, "SR", D(3000))
        self.assertEqual(row["constraints"]["VOLUME"], D("5657.730") * D(".6814"))
        self.assertEqual(row["tank_loading_basis_status"], "planning_estimate")
        self.assertEqual(row["draft_methods"]["load"], "not_modelled")
        gas["capacity_evidence"] = {"tank_loading": {"status": "approved_matching_condition",
            "condition": "nh3_loading", "source": "Synthetic certificate", "observed_on": "2026-12-07",
            "density_mt_m3": ".6814", "tank_m3": "5657.730", "tank_volume_basis": "usable"}}
        self.assertEqual(capacity_screen(case, "SR", D(3000))["tank_loading_basis_status"], "approved_matching_condition")
        case["gas"]["density_mt_m3"] = ".67"
        self.assertEqual(capacity_screen(case, "SR", D(3000))["tank_loading_basis_status"], "planning_estimate")
        gas["tank_m3"] = None
        row = capacity_screen(case, "SR", D(3000))
        self.assertEqual((row["status"], row["binding"]), ("PROVISIONAL", "DOCUMENTED_CARGO_LIMIT"))
        self.assertIsNone(row["new_cargo_usable_utilisation_pct"])
        gas.update(ammonia_cargo_limit_mt=None, dwt_mt=None)
        self.assertEqual(capacity_screen(case, "SR", D(3000))["status"], "INPUT_ERROR")
        gas["compatibility"] = "incompatible"
        self.assertEqual(capacity_screen(case, "SR", D(3000))["status"], "COMPATIBILITY_FAIL")

    def test_policy_does_not_change_eligible_voyage_costs_or_historical_results(self):
        legacy = golden()
        old = calculate(legacy, vessel_class="SR")["classes"]["SR"]["nominal"]
        refined = deepcopy(legacy)
        refined["capacity_policy"] = CAPACITY_POLICY
        new = calculate(refined, vessel_class="SR")["classes"]["SR"]["nominal"]
        for key in ("ledger", "total_usd", "minimum_offer_usd_mt", "days"):
            self.assertEqual(new[key], old[key], key)
        self.assertNotIn("total_occupied_volume_m3", old["capacity"])
