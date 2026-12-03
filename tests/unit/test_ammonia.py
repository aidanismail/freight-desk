from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal as D
from json import loads
from pathlib import Path
from unittest import TestCase

from pilog_cfr_dss.application.freight_desk import default_case, override, set_commodity
from pilog_cfr_dss.calculations.ammonia import ammonia_capacity, transfer_days
from pilog_cfr_dss.calculations.freight_desk import calculate, screen_nominal_vessel

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = loads((ROOT / "tests/fixtures/ammonia_fd5_golden.json").read_text(encoding="utf-8"))


def draft():
    case = default_case(ROOT, {"tc_rates": {}, "bunkers": {}, "fetched_at": None}, {})
    set_commodity(case, "ammonia", ROOT)
    return case


def golden():
    case = draft()
    for key, value in GOLDEN["edits"].items():
        override(case, key, deepcopy(value))
    return case


def nominal(case, family="SR"):
    return calculate(case, vessel_class=family)["classes"][family]["nominal"]


class AmmoniaTests(TestCase):
    def test_decimal_golden_ledger_reconciles(self):
        row = nominal(golden())
        self.assertEqual(row["status"], "PROVISIONAL")
        expected = GOLDEN["expected"]
        for key in ("days", "bunker_usd", "hire_usd", "voyage_expenses_usd", "total_usd",
                    "freight_usd_mt", "minimum_offer_usd_mt"):
            value = D(expected[key])
            self.assertEqual(row[key].quantize(value), value, key)
        for key in ("vlsfo_mt", "lsmgo_mt"):
            value = D(expected[key])
            self.assertEqual(sum(line[key] for line in row["ledger"]).quantize(value), value)
        self.assertEqual(row["commercial"]["surplus_usd"].quantize(D(".01")), D(expected["surplus_usd"]))
        self.assertEqual(row["commercial"]["net_freight_revenue_usd"], D("360000"))
        self.assertEqual(row["capacity"]["constraints"]["VOLUME"], D("3778.07367756"))
        self.assertEqual(row["capacity"]["limit_mt"], D("3778.073"))
        self.assertEqual(row["capacity"]["binding"], "DOCUMENTED_CARGO_LIMIT")
        self.assertEqual(row["capacity"]["volume_required_m3"].quantize(D(".01")), D("4402.70"))
        self.assertEqual(row["ledger"][0]["start_at"], row["timeline"]["charter_start"])
        self.assertEqual(row["ledger"][-1]["end_at"], row["timeline"]["charter_end"])
        for first, second in zip(row["ledger"], row["ledger"][1:]):
            self.assertEqual(first["end_at"], second["start_at"])
        start = datetime.fromisoformat(row["timeline"]["charter_start"])
        end = datetime.fromisoformat(row["timeline"]["charter_end"])
        self.assertAlmostEqual((end - start).total_seconds(), float(row["days"] * 86400), places=5)

    def test_capacity_boundary_and_both_candidates(self):
        case = draft()
        result = screen_nominal_vessel(case, D("15091.089610380"))
        self.assertEqual(result["smallest_nominal_fit"], "Handy SR")
        self.assertEqual(result["candidates"]["SR"]["status"], "CAPACITY_FAIL")
        handy = result["candidates"]["Handy SR"]
        self.assertEqual(handy["limit_mt"], D("15091.089610380"))
        self.assertEqual(handy["status"], "PROVISIONAL")
        for quantity in (D("15091.089610381"), D("15100")):
            self.assertEqual(screen_nominal_vessel(case, quantity)["candidates"]["Handy SR"]["status"], "CAPACITY_FAIL")
        case["profiles"]["SR"]["tank_m3"] = None
        candidates = screen_nominal_vessel(case, D("3000"))["candidates"]
        self.assertEqual(candidates["SR"]["status"], "INPUT_ERROR")
        self.assertTrue(candidates["Handy SR"]["feasible"])

    def test_independent_weight_draft_and_net_caps(self):
        case = golden()
        profile = case["profiles"]["SR"]
        profile.update(dwcc_mt="3200", retained_heel_mt="100", documented_limit_basis="net")
        port = case["ports"]["load"]
        port.update(draft_cargo_limit_mt="3050", draft_limit_m="7.4")
        cap = ammonia_capacity(case, profile, D("3000"))
        self.assertEqual(cap["binding"], "DRAFT_LOAD")
        self.assertEqual(cap["constraints"]["DOCUMENTED_CARGO_LIMIT"], D("3778.073"))
        self.assertEqual(cap["constraints"]["VOLUME"], D("3678.07367756"))
        port["draft_cargo_limit_mt"] = None
        self.assertEqual(ammonia_capacity(case, profile, D("3000"))["binding"], "WEIGHT")
        profile.update(tank_volume_basis="usable", documented_limit_basis="gross_with_heel")
        cap = ammonia_capacity(case, profile, D("3000"))
        self.assertEqual(cap["usable_volume_m3"], D("5657.730"))
        self.assertIsNone(cap["usable_tank_fraction"])
        self.assertEqual(cap["constraints"]["DOCUMENTED_CARGO_LIMIT"], D("3678.073"))
        profile["non_cargo_allowance_mt"] = "0"
        self.assertEqual(nominal(case)["error"], "CHOOSE_DWCC_OR_ALLOWANCE")

    def test_tolerance_can_select_handy_sr_before_costing(self):
        case = golden()
        case.update(cargo_mt="3600", tolerance_percent="10")
        result = calculate(case, vessel_class="auto")
        self.assertEqual(result["vessel_class"], "Handy SR")
        self.assertEqual(result["selection_basis"], "full_tolerance")
        self.assertEqual(set(result["classes"]), {"Handy SR"})
        self.assertEqual(result["quantities"]["maximum"], D("3960"))
        case["profiles"]["Handy SR"]["compatibility"] = "incompatible"
        fallback = calculate(case, vessel_class="auto")
        self.assertEqual(fallback["vessel_class"], "SR")
        self.assertEqual(fallback["selection_basis"], "nominal_only")

    def test_known_failures_and_unknown_have_same_capacity_fields(self):
        case = golden()
        original = nominal(case)["capacity"]
        case["ports"]["discharge"]["compatibility"] = "incompatible"
        incompatible = nominal(case)
        self.assertEqual(incompatible["status"], "COMPATIBILITY_FAIL")
        self.assertIsNone(incompatible["freight_usd_mt"])
        case["ports"]["discharge"]["compatibility"] = "unverified"
        case["cargo_mt"] = "5000"
        failed = nominal(case)
        self.assertEqual(failed["status"], "CAPACITY_FAIL")
        self.assertEqual(set(failed["capacity"]), set(original))
        self.assertIsNone(failed["minimum_offer_usd_mt"])

    def test_reject_bad_numeric_inputs(self):
        for key, value in (("tank_m3", "0"), ("tank_m3", "NaN"), ("usable_tank_fraction", "1.1"),
                           ("speed_knots", "0"), ("hire_usd_day", "-1"), ("retained_heel_mt", "-1")):
            with self.subTest(field=key):
                case = golden()
                case["profiles"]["SR"][key] = value
                self.assertEqual(nominal(case)["status"], "INPUT_ERROR")
        case = golden()
        case["gas"]["density_mt_m3"] = "0.684"
        with self.assertRaisesRegex(ValueError, "INVALID_AMMONIA_DENSITY"):
            calculate(case)

    def test_voyage_scope_and_independent_speeds(self):
        case = golden()
        gas = case["gas"]
        gas["positioning"].update(distance_nm="720", speed_knots="10", sea_margin_percent="20")
        gas["return"].update(distance_nm="1000", speed_knots="10")
        expected = {
            "round_trip": ("laden", "return"),
            "positioning_laden": ("positioning", "laden"),
            "laden_only": ("laden",),
            "positioning_and_return": ("positioning", "laden", "return"),
        }
        for scope, legs in expected.items():
            with self.subTest(scope=scope):
                gas["voyage_scope"] = scope
                row = nominal(case)
                self.assertEqual(tuple(row["legs"]), legs)
                if "positioning" in legs:
                    self.assertEqual(row["legs"]["positioning"]["days"], D("3.6"))
                if "return" in legs:
                    self.assertEqual(row["legs"]["return"]["days"].quantize(D(".0001")), D("4.1667"))
                self.assertEqual(len([entry for entry in row["ledger"] if entry["activity_code"] == "bunkering"]), 1)
        gas["return"]["distance_nm"] = "0"
        self.assertEqual(nominal(case)["status"], "INPUT_ERROR")

    def test_transfer_units_and_working_calendar(self):
        start = datetime(2026, 12, 3, 0, tzinfo=timezone.utc)
        port = {"transfer_hours_basis": "elapsed"}
        for method, value in (("mt_hour", "681.4"), ("m3_hour", "1000"), ("mt_day", "16353.6")):
            port.update(transfer_method=method, transfer_value=value)
            self.assertEqual(transfer_days(port, D("8176.8"), D(".6814"), start), (D(".5"), D(".5")))
        port.update(transfer_method="fixed_days", transfer_value="1.4")
        self.assertEqual(transfer_days(port, D("1000"), D(".6814"), start), (D("1.4"), D("1.4")))
        port.update(transfer_hours_basis="working")
        with self.assertRaisesRegex(ValueError, "FIXED_GAS_TRANSFER"):
            transfer_days(port, D("1000"), D(".6814"), start)
        port.update(transfer_method="mt_hour", transfer_value="1000",
                    calendar={"timezone": "UTC", "windows": {"3": [[60, 360]]}})
        self.assertEqual(transfer_days(port, D("3000"), D(".6814"), start),
                         (D(".125"), D(1) / 6))

    def test_calendar_separates_idle_and_pumping_fuel(self):
        case = golden()
        case["ports"]["load"].update(time_basis="calendar", transfer_hours_basis="working", transfer_method="mt_hour",
            transfer_value="1000", calendar={"timezone": "UTC", "windows": {"3": [[60, 360]]}})
        profile = case["profiles"]["SR"]
        profile["port_fuel_basis"] = "by_activity"
        profile["port_fuel_modes"] = {
            mode: {"vlsfo_mt_day": "0", "lsmgo_mt_day": value}
            for mode, value in (("idle", "4"), ("load", "24"), ("discharge", "8"), ("bunker", "12"))
        }
        row = nominal(case)
        self.assertTrue(row["feasible"])
        ledger = {item["activity_code"]: item for item in row["ledger"]}
        self.assertEqual(ledger["load"]["lsmgo_mt"], D("3"))
        self.assertEqual(ledger["load_calendar_idle"]["lsmgo_mt"].quantize(D(".0001")), D(".1667"))
        self.assertEqual(ledger["load_calendar_idle"]["port_da_usd"], D("0"))
        self.assertEqual(row["port_da_usd"], D("40000"))

    def test_tolerance_payable_basis_and_quotes(self):
        case = golden()
        case["tolerance_percent"] = "30"
        case["gas"].update(payable_basis="contract_ratio", payable_mt="2900", delivered_mt="2950")
        result = calculate(case, vessel_class="SR")["classes"]["SR"]
        self.assertEqual(result["minimum"]["cargo_mt"], D("2100"))
        self.assertEqual(result["minimum"]["payable_mt"], D("2030"))
        self.assertEqual(result["nominal"]["delivered_mt"], D("2950"))
        self.assertEqual(result["nominal"]["commercial"]["net_freight_revenue_usd"], D("348000"))
        self.assertNotEqual(result["minimum"]["port_times"]["load"]["operation_days"],
                            result["nominal"]["port_times"]["load"]["operation_days"])
        self.assertIsNone(result["maximum"]["freight_usd_mt"])
        case["selling_freight_usd_mt"] = None
        row = nominal(case)
        self.assertIsNone(row["commercial"])
        case["selling_freight_usd_mt"] = str(row["freight_usd_mt"])
        self.assertEqual(nominal(case)["commercial"]["tce_usd_day"].quantize(D(".01")), D("16000.00"))
        case["selling_freight_usd_mt"] = "100"
        self.assertGreater(nominal(case)["commercial"]["shortfall_usd"], 0)

    def test_additional_activity_cost_and_duration_count_once(self):
        case = golden()
        case["other_costs"].append({"id": "fixture-delay", "label": "Synthetic delay", "amount": "50",
                                    "source": "Synthetic fixture", "unit": "USD",
                                    "duration_days": "1", "stage": "after_laden", "fuel_mode": "idle"})
        row = nominal(case)
        self.assertEqual(row["other_usd"], D("5050"))
        entries = [line for line in row["ledger"] if line.get("activity_code") == "other:fixture-delay"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["total_usd"], D("20550"))
        self.assertEqual(entries[0]["source"], "Synthetic fixture")
        case["other_costs"].append(case["other_costs"][-1])
        self.assertEqual(nominal(case)["error"], "INVALID_OR_DUPLICATE_OTHER_COST")

    def test_auto_costs_only_the_first_capacity_fit(self):
        case = golden()
        case["profiles"]["Handy SR"].update(deepcopy(case["profiles"]["SR"]))
        case["profiles"]["Handy SR"].update(tank_m3="22000", ammonia_cargo_limit_mt=None, hire_usd_day="10000")
        result = calculate(case, vessel_class="auto")
        self.assertEqual(result["vessel_class"], "SR")
        self.assertEqual(set(result["classes"]), {"SR"})
        case["profiles"]["SR"]["hire_usd_day"] = None
        result = calculate(case, vessel_class="auto")
        self.assertEqual(result["vessel_class"], "SR")
        self.assertIsNone(result["classes"]["SR"]["nominal"]["freight_usd_mt"])
        case["cargo_mt"] = "5000"
        result = calculate(case, vessel_class="auto")
        self.assertEqual(result["vessel_class"], "Handy SR")
        self.assertEqual(set(result["classes"]), {"Handy SR"})
