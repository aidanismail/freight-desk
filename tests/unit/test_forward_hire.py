from copy import deepcopy
from datetime import date, datetime, timezone
import json
from unittest import TestCase

from pilog_cfr_dss.calculations.forward_hire import add_months, forward_hire
from pilog_cfr_dss.sources.ffa import parse_braemar_forward, parse_freightx_forward, parse_ifchor_forward


NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
FX_HTML = """<h2>FFA Forward Curves | 4 December 2026</h2>
<script>const ffaQuotes={"hdy":[["Jan 27",18250,18500],["Feb 27",15750,16000],["Mar 27",17000,17250]],
 "smx":[["Jan 27",18400,18600],["Feb 27",17150,17400],["Mar 27",18150,18400],
 ["Q1 27",17950,18050],["Q2 27",18000,18200],["Q4 27",19000,19200]]};</script>"""
IFCHOR_PAYLOAD = {"email_datetime": "2026-12-07T09:33:21+00:00", "ffas": {
    "period0": "Jan-27", "smx-qbid-period0": 18450, "smx-qoffer-period0": 18750,
    "period1": "Feb-27", "smx-qbid-period1": 17050, "smx-qoffer-period1": 17350,
    "period2": "Q1-27", "smx-qbid-period2": 17800, "smx-qoffer-period2": 18200,
}}
BRAEMAR_PAYLOAD = {"data": {"brokerSite": {"ticker": [
    {"name": "Smax", "products": [
        {"name": "Dec", "price": "21000"}, {"name": "Jan", "price": "18575"},
        {"name": "Q2", "price": "18150"}, {"name": "Cal27", "price": "17600"}]},
    {"name": "Handy", "products": [{"name": "Jan", "price": "18000"}]},
]}}}


def market():
    return {"valuation_on": "2026-12-07", "freightx": parse_freightx_forward(FX_HTML, NOW),
            "ifchor": parse_ifchor_forward(json.dumps(IFCHOR_PAYLOAD).encode(), NOW)}


def extended_market():
    result = market()
    result.update(horizon_months=12,
                  braemar=parse_braemar_forward(json.dumps(BRAEMAR_PAYLOAD).encode(), NOW))
    return result


class ForwardHireTests(TestCase):
    def setUp(self):
        self.case = {"commodity": "urea_granular", "formula_version": "FD.4", "ffa_market": market()}

    def test_curve_is_available_with_no_laycan(self):
        forward = forward_hire(self.case, "Supramax")
        self.assertEqual(forward["status"], "spot")
        self.assertEqual([(row["month"], row["usd_day"], row["provider"]) for row in forward["points"]], [
            ("2027-01", "18600", "IFCHOR Galbraiths"), ("2027-02", "17200", "IFCHOR Galbraiths"),
            ("2027-03", "18275", "FreightX"),
        ])
        self.assertTrue(forward["points"][2]["fallback"])
        self.assertTrue(forward_hire(self.case, "Ultramax")["proxy"])
        self.assertEqual(forward_hire(self.case, "Handysize")["points"][0]["usd_day"], "18375")
        self.assertIsNone(forward_hire({"commodity": "ammonia"}, "Handysize"))

    def test_exact_calendar_boundaries_and_missing_contract(self):
        for day, expected in (("2027-01-07", "spot"), ("2027-01-08", "applied"),
                              ("2027-03-07", "applied"), ("2027-03-08", "outside_horizon")):
            self.case["laycan_on"] = day
            self.assertEqual(forward_hire(self.case, "Supramax")["status"], expected)
        self.case["laycan_on"] = "2027-03-07"
        del self.case["ffa_market"]["freightx"]["series"]["S10TC"]["2027-03"]
        self.assertEqual(forward_hire(self.case, "Supramax")["status"], "missing")
        self.assertEqual(add_months(date(2027, 1, 31), 1), date(2027, 2, 28))

    def test_quote_parsers_keep_quarters_and_ignore_bad_pairs_and_duplicates(self):
        bad = deepcopy(IFCHOR_PAYLOAD)
        bad["ffas"]["smx-qbid-period0"] = 50000
        parsed = parse_ifchor_forward(json.dumps(bad).encode(), NOW)
        self.assertEqual(set(parsed["series"]["S10TC"]), {"2027-02", "2027-Q1"})
        duplicate = FX_HTML.replace('["Mar 27",18150,18400]', '["Mar 27",18150,18400],["Mar 27",1,2]')
        self.assertNotIn("2027-03", parse_freightx_forward(duplicate, NOW)["series"]["S10TC"])
        with self.assertRaisesRegex(ValueError, "INVALID_FFA_DATE"):
            parse_freightx_forward(FX_HTML, NOW.replace(day=1))

    def test_braemar_public_single_quote_rolls_year_and_leaves_observation_date_unknown(self):
        report = extended_market()["braemar"]
        self.assertEqual(report["series"]["S10TC"]["2027-01"], {"usd_day": "18575"})
        self.assertEqual(report["series"]["S10TC"]["2027-Q2"], {"usd_day": "18150"})
        self.assertEqual(report["series"]["HS7TC"]["2027-01"], {"usd_day": "18000"})
        self.assertNotIn("2027-12", report["series"]["S10TC"])
        self.assertIsNone(report["observed_on"])
        self.assertEqual(report["delay_minutes"], 30)
        blank = json.dumps({"data": {"brokerSite": {"ticker": []}}}).encode()
        with self.assertRaisesRegex(ValueError, "BRAEMAR_FFA_NOT_FOUND"):
            parse_braemar_forward(blank, NOW)

    def test_twelve_month_range_combines_quotes_and_uses_quarter_only_for_missing_months(self):
        self.case["ffa_market"] = extended_market()
        ifchor = self.case["ffa_market"]["ifchor"]["series"]["S10TC"]["2027-01"]
        ifchor.update(bid="18450", offer="18550", usd_day="18500")
        freightx = self.case["ffa_market"]["freightx"]["series"]["S10TC"]
        freightx["2027-01"] = {"usd_day": "18600"}
        forward = forward_hire(self.case, "Supramax")
        self.assertEqual([point["month"] for point in forward["points"]], [f"2027-{month:02}" for month in range(1, 13)])
        january = forward["points"][0]
        self.assertEqual(january["source_count"], 3)
        self.assertEqual(january["usd_day"], "18500")
        self.assertEqual((january["range"]["low"]["usd_day"], january["range"]["low"]["provider"]),
                         ("18450", "IFCHOR Galbraiths"))
        self.assertEqual((january["range"]["high"]["usd_day"], january["range"]["high"]["provider"]),
                         ("18600", "FreightX"))
        self.assertEqual(forward["points"][2]["contract_period"], "2027-03")
        quarters = forward["points"][3:6]
        self.assertTrue(all(point["contract_period"] == "2027-Q2" for point in quarters))
        self.assertTrue(all(point["range"] == quarters[0]["range"] for point in quarters))
        self.assertEqual(forward["points"][6], {"month": "2027-07"})
        for date_text, status in (("2027-01-07", "spot"), ("2027-03-07", "applied"), ("2027-05-20", "applied"),
                                  ("2027-07-08", "missing"), ("2027-12-07", "applied"), ("2027-12-08", "outside_horizon")):
            self.case["laycan_on"] = date_text
            self.assertEqual(forward_hire(self.case, "Supramax")["status"], status)
        self.assertEqual(forward_hire(self.case, "Ultramax")["points"][0]["provider"], "FreightX")
        handy = forward_hire(self.case, "Handysize")["points"][0]
        self.assertEqual(handy["series"], "HS7TC")
        self.assertEqual(handy["range"]["low"]["provider"], "Braemar")
