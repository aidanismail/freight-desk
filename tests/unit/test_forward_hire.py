from copy import deepcopy
from datetime import date, datetime, timezone
import json
from unittest import TestCase

from pilog_cfr_dss.calculations.forward_hire import add_months, forward_hire
from pilog_cfr_dss.sources.ffa import parse_freightx_forward, parse_ifchor_forward


NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
FX_HTML = """<h2>FFA Forward Curves | 4 December 2026</h2>
<script>const ffaQuotes={"hdy":[["Jan 27",18250,18500],["Feb 27",15750,16000],["Mar 27",17000,17250]],
 "smx":[["Jan 27",18400,18600],["Feb 27",17150,17400],["Mar 27",18150,18400],["Q1 27",17950,18050]]};</script>"""
IFCHOR_PAYLOAD = {"email_datetime": "2026-12-07T09:33:21+00:00", "ffas": {
    "period0": "Jan-27", "smx-qbid-period0": 18450, "smx-qoffer-period0": 18750,
    "period1": "Feb-27", "smx-qbid-period1": 17050, "smx-qoffer-period1": 17350,
    "period2": "Q1-27", "smx-qbid-period2": 17800, "smx-qoffer-period2": 18200,
}}


def market():
    return {"valuation_on": "2026-12-07", "freightx": parse_freightx_forward(FX_HTML, NOW),
            "ifchor": parse_ifchor_forward(json.dumps(IFCHOR_PAYLOAD).encode(), NOW)}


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

    def test_quote_parsers_ignore_bad_pairs_duplicates_and_quarters(self):
        bad = deepcopy(IFCHOR_PAYLOAD)
        bad["ffas"]["smx-qbid-period0"] = 50000
        parsed = parse_ifchor_forward(json.dumps(bad).encode(), NOW)
        self.assertEqual(set(parsed["series"]["S10TC"]), {"2027-02"})
        duplicate = FX_HTML.replace('["Mar 27",18150,18400]', '["Mar 27",18150,18400],["Mar 27",1,2]')
        self.assertNotIn("2027-03", parse_freightx_forward(duplicate, NOW)["series"]["S10TC"])
        with self.assertRaisesRegex(ValueError, "INVALID_FFA_DATE"):
            parse_freightx_forward(FX_HTML, NOW.replace(day=1))
