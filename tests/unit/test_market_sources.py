from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from pilog_cfr_dss.sources.fearnpulse import normalize_payloads, _request
from pilog_cfr_dss.sources.shipandbunker import parse_prices
from datetime import datetime
from pilog_cfr_dss.sources.voyage_profiles import read_profiles
from pilog_cfr_dss.reporting.formatting import price_time
from decimal import Decimal as D

ROOT = Path(__file__).resolve().parents[2]


def sample_payloads():
    return {
        "fearnpulse_report.json": json.dumps({"data": {"report": [{"id": "test-report", "created_at": "2026-10-21T12:00:00+00:00"}]}}),
        "fearnpulse_tc.json": json.dumps({"data": {"rate_meta": [
            {"info": {"route": "Handysize (38 000 dwt)", "rate_type": "BULK", "rate_subtype": "TC"},
             "rates": [{"date": "2026-10-21", "rate": 14500}, {"date": "2026-10-14", "rate": 15500}]},
            {"info": {"route": "Supramax (58 000 dwt)", "rate_type": "BULK", "rate_subtype": "TC"},
             "rates": [{"date": "2026-10-21", "rate": 17500}]}]}}),
        **{f"fearnpulse_{key}.json": json.dumps({"columns": ["tsid", "value", "date", "jobid"],
            "data": [[key, rate, 1782864000000, 15]]}) for key, rate in ((306, 458), (307, 902))},
    }


class MarketParserTests(unittest.TestCase):
    def normalize(self, raw=None):
        return normalize_payloads(raw or sample_payloads(), "2026-10-27T02:00:00+00:00")

    def test_actual_value_unit_date_and_fetch_are_distinct(self):
        s = self.normalize()
        self.assertEqual(s["tc_rates"]["Handysize"]["value"], "14500")
        self.assertEqual(s["tc_rates"]["Supramax"]["unit"], "USD/day")
        self.assertEqual(s["bunkers"]["fo_price_usd_mt"]["source_observed_on"], "2026-07-01")
        self.assertEqual(s["tc_rates"]["Handysize"]["source_observed_on"], "2026-10-21")
        self.assertNotEqual(s["fetched_at"], s["report_published_at"])
        self.assertEqual(s["tc_rates"]["Handysize"]["commission_basis"], "not_stated_by_source")

    def test_missing_required_class_does_not_fall_back(self):
        raw = sample_payloads(); data = json.loads(raw["fearnpulse_tc.json"])
        data["data"]["rate_meta"].pop()
        raw["fearnpulse_tc.json"] = json.dumps(data)
        with self.assertRaisesRegex(ValueError, "MISSING_REQUIRED_CLASS"):
            self.normalize(raw)

    def test_zero_negative_and_nonfinite_rates_rejected(self):
        for value in (0, -1, "NaN", "Infinity"):
            with self.subTest(value=value):
                raw = sample_payloads(); data = json.loads(raw["fearnpulse_tc.json"])
                data["data"]["rate_meta"][0]["rates"][0]["rate"] = value
                raw["fearnpulse_tc.json"] = json.dumps(data)
                with self.assertRaises(ValueError):
                    self.normalize(raw)

    def test_graphql_errors_and_changed_ts_schema_rejected(self):
        for key, value in (("fearnpulse_tc.json", {"errors": [{"message": "schema changed"}]}),
                           ("fearnpulse_306.json", {"columns": ["wrong"], "data": []})):
            raw = sample_payloads(); raw[key] = json.dumps(value)
            with self.assertRaises(ValueError):
                self.normalize(raw)

    def test_duplicate_class_and_future_observation_rejected(self):
        for duplicate in (True, False):
            raw = sample_payloads(); data = json.loads(raw["fearnpulse_tc.json"])
            if duplicate:
                data["data"]["rate_meta"].append(deepcopy(data["data"]["rate_meta"][0]))
            else:
                data["data"]["rate_meta"][0]["rates"][0]["date"] = "2026-10-28"
            raw["fearnpulse_tc.json"] = json.dumps(data)
            with self.assertRaisesRegex(ValueError, "AMBIGUOUS_TC"):
                self.normalize(raw)

    def test_column_mapping_not_positional_guess(self):
        raw = sample_payloads()
        raw["fearnpulse_306.json"] = json.dumps({"columns": ["date", "value", "tsid"], "data": [[1782864000000, 458, 306]]})
        self.assertEqual(self.normalize(raw)["bunkers"]["fo_price_usd_mt"]["value"], "458")

    def test_future_or_duplicate_bunker_observations_are_rejected(self):
        for rows in ([[306, 458, 1893456000000]],
                     [[306, 458, 1782864000000], [306, 999, 1782864000000]]):
            with self.subTest(rows=rows):
                raw = sample_payloads()
                raw["fearnpulse_306.json"] = json.dumps({"columns": ["tsid", "value", "date"], "data": rows})
                with self.assertRaisesRegex(ValueError, "AMBIGUOUS_BUNKER_DATE"):
                    self.normalize(raw)

    def test_exact_decimal_not_binary_float_round_trip(self):
        raw = sample_payloads()
        raw["fearnpulse_306.json"] = '{"columns":["tsid","value","date"],"data":[[306,458.1234567890123456789,1782864000000]]}'
        self.assertEqual(self.normalize(raw)["bunkers"]["fo_price_usd_mt"]["value"], "458.1234567890123456789")

    def test_network_failure_has_bounded_retry_and_no_quote(self):
        with patch("pilog_cfr_dss.sources.fearnpulse.urlopen", side_effect=OSError("offline")) as request:
            with self.assertRaisesRegex(OSError, "offline"):
                _request("https://fearnpulse.com/")
        self.assertEqual(request.call_count, 2)


class ShipAndBunkerParserTests(unittest.TestCase):
    def test_selects_newest_date_and_matching_grades_instead_of_changes(self):
        html = """<table class="port-prices">
        <tr><th>Date</th><th>LSMGO</th><th>HSFO</th><th>VLSFO</th><th>MGO</th></tr>
        <tr><td><span class="rl-full">Thu, Nov 26</span></td>
        <td><span class="price-val">1,077.50</span></td><td></td>
        <td><span class="price-val">811.50</span></td><td></td></tr>
        <tr><td><span class="rl-full">Fri, Nov 27</span></td>
        <td><span class="price-val">1,090.00</span><span class="price-chg">12.50</span></td>
        <td><span class="price-val">612.50</span></td>
        <td><span class="price-val">831.50</span><span class="price-hl">866.50</span></td>
        <td><span class="price-val">1,111.00</span></td></tr></table>"""
        fetched = datetime.fromisoformat("2026-11-30T04:00:00+00:00")
        result = parse_prices(html, fetched)
        self.assertEqual(result["observed_on"], "2026-11-27")
        self.assertEqual(result["prices"], {"VLSFO": "831.50", "LSMGO": "1090.00"})
        with self.assertRaisesRegex(ValueError, "tidak lengkap"):
            parse_prices(html.replace("1,090.00", "—"), fetched)


class WorkbookProfilesTests(unittest.TestCase):
    def test_all_four_profiles_classified_and_laden_inputs_mapped(self):
        result = read_profiles(ROOT / "data/sources/operations/voyage-estimate.xlsx")
        profiles = {p["sheet"]: p for p in result["profiles"]}
        self.assertEqual(set(profiles), {"Bontang-Mundra", "Bontang-Davao", "Bontang-Bangkok", "Bontang-Hai Phong"})
        self.assertEqual(profiles["Bontang-Mundra"]["fields"]["dwt_mt"], "36000")
        self.assertEqual(profiles["Bontang-Davao"]["fields"]["speed_knots"], "12.5")
        self.assertEqual(profiles["Bontang-Bangkok"]["fields"]["speed_knots"], "12")
        self.assertEqual(profiles["Bontang-Hai Phong"]["vessel_class"], "Supramax")
        self.assertFalse(any(p["market_class_proxy"] for p in profiles.values()))
        self.assertEqual(D(profiles["Bontang-Mundra"]["fields"]["port_do_mt_day"]), D("2.52"))
        self.assertTrue(all(D(p["fields"]["dwt_mt"]) <= 60000 for p in profiles.values()))
        self.assertNotIn("baltic", json.dumps(result).lower())

    def test_two_handysize_two_supramax_have_distinct_physical_assumptions(self):
        from collections import Counter
        result = read_profiles(ROOT / "data/sources/operations/voyage-estimate.xlsx")
        profiles = result["profiles"]
        self.assertEqual(Counter(p["vessel_class"] for p in profiles), {"Handysize":2,"Supramax":2})
        self.assertEqual({p["fields"]["dwt_mt"] for p in profiles},{"36000","38000","54000","58000"})
        for key in ("speed_knots","sea_fo_mt_day","sea_do_mt_day","port_do_mt_day","running_usd_day"):
            self.assertEqual(len({p["fields"][key] for p in profiles}),4,key)
        self.assertTrue(all(p["source_status"] == "simulation_only_workbook_vessel_profile" for p in profiles))
        self.assertTrue(all("sintetis" in p["note"] for p in profiles))
        self.assertEqual({p["profile_id"] for p in profiles},{"ve_sheet1","ve_aqaba","ve_sby","ve_godau"})
        self.assertEqual([p["market_family"] for p in profiles],["Handysize","Handysize","Supramax","Supramax"])
