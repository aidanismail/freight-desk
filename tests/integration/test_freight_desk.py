from copy import deepcopy
from decimal import Decimal as D, localcontext
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from freight_desk.application.freight_desk import (
    default_case, evaluate, export_case, import_case, matrix, override, digest, select_terms, sync_fearnpulse)
from freight_desk.calculations.freight_desk import calculate
from freight_desk.sources.fearnpulse import latest_saved
from freight_desk.sources.fertilizer_reports import read_assessments, for_product, _read, destination_context, nearby_freight, market_context
from freight_desk.reporting.commercial_brief import commercial_brief
from tests.unit.test_freight_desk import example
from freight_desk.models.freight_desk import terms_catalog
def benchmark():
    return {"provider": "FreightX", "observed_on": "2026-12-01", "fetched_at": "2026-12-02T00:00:00+00:00",
            "source_sha256": "demo", "source_url": "https://freightx.gr/reports/",
            "series": {code: {"value": value, "unit": "USD/day", "page": 1}
                       for code, value in (("HS7TC", "16000"), ("S11TC", "22000"))}}

ROOT=Path(__file__).resolve().parents[2]
LEGACY_CASE = ROOT / "tests/fixtures/fd3_bontang_hai_phong.json"


class FreightIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case=default_case(ROOT,latest_saved(ROOT))

    def test_new_case_defaults_to_zero_time_margin_for_each_port(self):
        for side in ("load", "discharge"):
            self.assertEqual(self.case["ports"][side]["time_margin_percent"], "0")

    def test_class_hire_is_used_in_engine_brief_and_replay(self):
        from freight_desk.application.freight_desk import apply_hire_benchmark
        c = deepcopy(self.case)
        data = benchmark()
        apply_hire_benchmark(c, data)
        result = evaluate(c)
        handy = result["classes"]["Handysize"]["nominal"]
        supra = result["classes"]["Supramax"]["nominal"]
        self.assertEqual(handy["hire_rate_usd_day"], D("16000"))
        self.assertEqual(supra["hire_rate_usd_day"], D("22000"))
        with localcontext() as ctx:
            ctx.prec = 40
            self.assertEqual(handy["hire_usd"], handy["days"] * D("16000"))
        brief = commercial_brief(result)
        self.assertIn("FreightX HS7TC", brief)
        restored = import_case(export_case(c))
        self.assertEqual(calculate(restored), calculate(c))
        override(c, "profiles.Handysize.hire_usd_day", "12000")
        apply_hire_benchmark(c, data)
        self.assertEqual(calculate(c)["classes"]["Handysize"]["nominal"]["hire_rate_usd_day"], D("12000"))

    def test_bunker_refresh_updates_provenance_and_keeps_manual_price(self):
        case = deepcopy(self.case)
        override(case, "fuel.LSMGO.value", "700")
        market = deepcopy(case["market_snapshot"])
        market["bunkers"]["fo_price_usd_mt"].update(value="500", source_observed_on="2026-11-19")
        market["bunkers"]["do_price_usd_mt"]["value"] = "900"
        sync_fearnpulse(case, market)
        self.assertEqual(case["fuel"]["VLSFO"]["value"], "500")
        self.assertEqual(case["sources"]["fuel.VLSFO.value"]["observation_date"], "2026-11-19")
        self.assertEqual(case["sources"]["fuel.VLSFO.value"]["original"], "500")
        self.assertEqual(case["fuel"]["LSMGO"]["value"], "700")
        self.assertEqual(case["sources"]["fuel.LSMGO.value"]["status"], "manual_override")

    def test_missing_and_zero_hire_do_not_produce_a_free_voyage(self):
        case = deepcopy(self.case)
        case["profiles"]["Handysize"]["hire_usd_day"] = None
        case["profiles"]["Supramax"]["hire_usd_day"] = "0"
        case["profiles"]["Ultramax"]["hire_usd_day"] = "0"
        result = evaluate(case)
        self.assertEqual(result["classes"]["Supramax"]["nominal"]["error"], "HIRE_MUST_BE_POSITIVE")
        self.assertEqual(result["recommendation"]["reasons"], ["VESSEL_INPUT_INCOMPLETE"])
        self.assertIn("Input perlu diperiksa", commercial_brief(result))

    def test_ammonia_market_ranks_parcels_by_route_and_keeps_product_prices_separate(self):
        snapshot = read_assessments(ROOT, scope="gas")
        ports = {"load": {"name": "Bontang", "country": "Indonesia"},
                 "discharge": {"name": "Ulsan", "country": "South Korea"}}
        for cargo, expected in (("14900", "58.20"), ("25300", "41.31")):
            rows = nearby_freight(snapshot, "ammonia", ports, cargo)
            self.assertEqual((rows[0]["low"], rows[0]["observation_date"]), (expected, "2026-09-09"))
            self.assertEqual(rows[0]["label"], "Bontang → Ulsan")
            self.assertTrue(all(row["product"] == "ammonia" and row["kind"] == "freight" for row in rows))
        prices = destination_context(snapshot, "ammonia", ports["discharge"])
        self.assertEqual({price["publisher"] for price in prices}, {"Argus", "Fertecon"})
        self.assertTrue(all(price["basis"] == "CFR" for price in prices))
        self.assertEqual(nearby_freight(snapshot, "urea_granular", ports, "14900"), [])

    def test_sources_for_three_products_and_no_fabricated_fertecon_chloride(self):
        snapshot=read_assessments(ROOT)
        self.assertFalse(snapshot["errors"])
        for product in ("urea_granular","ammonium_sulphate","ammonium_chloride"):
            rows=for_product(snapshot,product)
            self.assertTrue(rows)
            self.assertTrue(all(r["product"]==product and r["unit"]=="USD/MT" for r in rows))
        chloride=for_product(snapshot,"ammonium_chloride")
        self.assertEqual({r["publisher"] for r in chloride},{"Argus"})
        self.assertEqual((chloride[0]["low"],chloride[0]["high"]),("135","150"))
        self.assertEqual(chloride[0]["page"],2)
        self.assertEqual({r["publisher"] for r in for_product(snapshot,"ammonium_sulphate")},{"Argus","Fertecon"})

    def test_fertilizer_prices_do_not_change_cost_engine(self):
        c=deepcopy(self.case);base=calculate(c)
        ledger = base["classes"]["Handysize"]["nominal"]["ledger"]
        self.assertEqual([row["activity"] for row in ledger if row["activity"].startswith("Laut")], ["Laut bermuatan"])
        for product in ("ammonium_chloride","ammonium_sulphate"):
            c["commodity"]=product
            self.assertEqual(calculate(c),base)

    def test_report_excludes_wrong_unit_grade(self):
        rows=read_assessments(ROOT)["records"]
        self.assertTrue(all("$/st" not in r["label"] for r in rows))
        urea=for_product(read_assessments(ROOT),"urea_granular")
        self.assertTrue(all("prilled" not in r["label"].lower() for r in urea))
        point=next(r for r in rows if r.get("symbol")=="SMEAA04")
        self.assertEqual((point["low"],point["high"]),("120.00","120.00"))

    def test_market_table_labels_product_and_keeps_route_benchmarks_separate(self):
        snapshot = read_assessments(ROOT)
        for product, port, country, label in (
            ("urea_granular", "Mundra", "India", "Urea granular"),
            ("ammonium_sulphate", "Hai Phong", "Vietnam", "Ammonium sulphate / ZA"),
            ("ammonium_chloride", "Hai Phong", "Vietnam", "Ammonium chloride"),
            ("ammonia", "Ulsan", "South Korea", "Amonia"),
        ):
            with self.subTest(product=product):
                context = market_context({"report_snapshot": snapshot, "cargo_mt": "15000", "commodity": product,
                    "ports": {"load": {"name": "Bontang", "country": "Indonesia"},
                              "discharge": {"name": port, "country": country}}})
                self.assertTrue(context["prices"])
                self.assertTrue(all(row["product_label"] == label for row in context["prices"]))
                for row in context["voyages"]:
                    self.assertEqual(row["product_label"], "Pupuk curah kering" if row["product"] == "dry_bulk_fertilizer" else label)
                if product == "ammonia":
                    self.assertEqual(context["voyages"][0]["label"], "Bontang → Ulsan")
                elif product == "urea_granular":
                    self.assertTrue(all(row["route_scope"] == "destination" for row in context["voyages"]))

    def test_hash_cache_mismatch_not_accepted(self):
        p=next((ROOT/"data/sources/market/argus").glob("Argus*Nitrogen*.pdf"))
        with self.assertRaisesRegex(ValueError,"CHANGED"):_read(str(p.resolve()),"wrong")

    def test_destination_region_preserves_product_and_basis(self):
        snapshot=read_assessments(ROOT)
        sea=destination_context(snapshot,"urea_granular","Vietnam")
        self.assertTrue(all(row["basis"]=="CFR" for row in sea))
        libya=destination_context(snapshot,"urea_granular","Libya")
        self.assertTrue(any("North Africa" in row["label"] for row in libya))
        self.assertTrue(all(row["basis"] == "FOB" for row in libya))
        chloride=destination_context(snapshot,"ammonium_chloride","India")
        self.assertEqual(chloride, [])

    def test_freight_assessment_ranks_geography_before_quantity(self):
        def port(name, country):
            return {"name": name, "country": country}

        def quote(label, cargo_kt, product="urea_granular"):
            return {"kind": "freight", "label": label, "cargo_kt": cargo_kt,
                    "product": product, "observation_date": "2026-09-10"}

        snapshot = {"records": [
            quote("China East – East Coast India", "45"),
            quote("China East – East Coast India", "35"),
            quote("China East – West Coast India", "30"),
            quote("Middle East – East Coast India", "30"),
            quote("India – China", "30"),
            quote("China East – East Coast India", "30", "ammonia"),
        ]}
        ports = {"load": port("Zhanjiang", "China"), "discharge": port("Haldia", "India")}
        east = nearby_freight(snapshot, "urea_granular", ports, "30000")
        self.assertEqual([int(row["cargo_mt"]) for row in east], [35000, 45000])
        self.assertTrue(all(row["route_scope"] == "route" for row in east))
        ports["load"] = port("Bontang", "Indonesia")
        fallback = nearby_freight(snapshot, "urea_granular", ports, "30000")
        self.assertEqual(fallback[0]["label"], "Middle East → East Coast India")
        self.assertEqual(len(fallback), 2)
        self.assertTrue(all(row["route_scope"] == "destination" for row in fallback))
        ports["discharge"] = port("Geelong", "Australia")
        self.assertEqual(nearby_freight(snapshot, "urea_granular", ports, "30000"), [])

    def test_package_exact_replay_and_tamper(self):
        original=calculate(self.case)
        exported = export_case(self.case)
        self.assertEqual(json.loads(exported)["format"], "FREIGHT-DESK.1")
        restored=import_case(exported)
        self.assertEqual(calculate(restored),original)
        payload=json.loads(export_case(self.case));payload["case"]["cargo_mt"]="1"
        with self.assertRaisesRegex(ValueError,"HASH"):import_case(json.dumps(payload).encode())
        with self.assertRaisesRegex(ValueError,"lama"):import_case(b'{"format":"PILOG-CASE.2"}')
        with self.assertRaises(ValueError):import_case(b'{"format":1,"format":2}')
        with self.assertRaises(ValueError):import_case(b'[]')
        with self.assertRaises(ValueError):import_case(b'null')
        changed=deepcopy(self.case)
        changed["terms_snapshot"]["SHINC"]["factor"]="1.2"
        with self.assertRaisesRegex(ValueError,"TERMS_VERSION"):calculate(changed)

    def test_legacy_package_keeps_its_format_and_input_hash(self):
        raw = LEGACY_CASE.read_bytes()
        original = json.loads(raw)
        restored = import_case(raw)
        self.assertEqual(json.loads(export_case(restored)), original)
        self.assertEqual(calculate(restored), calculate(original["case"]))
        renamed = {**original, "format": "FREIGHT-DESK.1"}
        with self.assertRaisesRegex(ValueError, "CASE_PACKAGE_SCHEMA_MISMATCH"):
            import_case(json.dumps(renamed).encode())

    def test_fd1_package_migration_preserves_calculation_and_checks_hash(self):
        old = json.loads(LEGACY_CASE.read_bytes())["case"]
        old["formula_version"] = "FD.1"
        for profile in old["profiles"].values():
            profile.pop("hire_usd_day")
        for port in old["ports"].values():
            port.pop("time_margin_percent")
        before = calculate(old)["classes"]
        raw = export_case(old)

        migrated = import_case(raw)
        self.assertEqual(migrated["formula_version"], "FD.2")
        self.assertEqual(calculate(migrated)["classes"], before)
        for port in migrated["ports"].values():
            self.assertEqual(port["time_margin_percent"], "0")
        self.assertEqual(migrated["sources"]["formula_version"]["status"], "migrated")

        tampered = json.loads(raw)
        tampered["case"]["cargo_mt"] = "1"
        with self.assertRaisesRegex(ValueError, "CASE_PACKAGE_HASH_MISMATCH"):
            import_case(json.dumps(tampered).encode())

    def test_override_preserves_source_and_original(self):
        c=deepcopy(self.case);old=digest(c)
        override(c,"hire_usd_day","14000")
        self.assertNotEqual(digest(c),old)
        self.assertEqual(c["sources"]["hire_usd_day"]["original"],"13000")
        self.assertEqual(c["sources"]["hire_usd_day"]["status"],"manual_override")

    def test_legacy_terms_replay_and_explicit_thex3_selection(self):
        c=deepcopy(self.case)
        c["terms_version"]="CMN-TERMS.1"
        c["terms_snapshot"]=json.loads(json.dumps(terms_catalog("CMN-TERMS.1")))
        old=digest(c)
        baseline=calculate(c)
        restored=import_case(export_case(c))
        self.assertEqual(digest(restored),old)
        self.assertEqual(calculate(restored),baseline)
        select_terms(restored,"load","THEX3")
        self.assertEqual(restored["terms_version"],"CMN-TERMS.2")
        self.assertIn("THEX3",restored["terms_snapshot"])
        self.assertGreater(calculate(restored)["classes"]["Handysize"]["nominal"]["days"],
                           baseline["classes"]["Handysize"]["nominal"]["days"])

    def test_brief_has_actions_five_sections_and_no_tender(self):
        result=evaluate(self.case);text=commercial_brief(result)
        for term in ("## Rekomendasi", "## Biaya voyage", "## Kapasitas dan tindakan", "## Durasi dan toleransi",
                     "## Dampak tarif jual", "Indikasi freight", "Belum dimodelkan", "Fearnpulse terakhir diambil"):
            self.assertIn(term,text)
        self.assertEqual(text.count("\n## "),5)
        for term in ("OE/HPS","putaran bid","winner","Gate A","SHA-256","Formula FD."):
            self.assertNotIn(term,text)
        self.assertIn("Isi tarif jual",text)
        c=deepcopy(self.case);c["selling_freight_usd_mt"]="1"
        result=evaluate(c)
        self.assertEqual(result["recommendation"]["status"],"PROVISIONAL")
        self.assertIn("SELLING_RATE_BELOW_MODELED_COST", result["recommendation"]["reasons"])
        self.assertIn("Naikkan minimal",commercial_brief(result))

    def test_recommendation_upper_limit_all_fail_and_tie(self):
        c=example();c["profiles"]["Handysize"]["grain_m3"]="40000";c["profiles"]["Supramax"]["grain_m3"]="40000"
        from freight_desk.decisions.freight_desk import recommend
        rec=recommend(calculate(c))
        self.assertIn("UPPER_TOLERANCE_NOT_FULLY_FEASIBLE",rec["reasons"])
        self.assertIn("EQUAL_COST_OPTIONS",rec["reasons"])
        c["cargo_mt"]="99999"
        self.assertEqual(recommend(calculate(c))["status"],"REVISE")

    def test_matrix_base_parity_manual_distance_no_mutation(self):
        c=deepcopy(self.case);c["distance_nm"]="4320";old=deepcopy(c)
        a=c["ports"]["load"];b=c["ports"]["discharge"]
        cells=matrix(c,[(a["name"],a["country"])],[(b["name"],b["country"])],"Handysize",ROOT)
        self.assertEqual(cells[0]["rate"],calculate(c)["classes"]["Handysize"]["nominal"]["freight_usd_mt"])
        self.assertEqual(cells[0]["delta"], 0)
        self.assertEqual(cells[0]["indication_delta"], 0)
        self.assertEqual(cells[0]["scenario"]["minimum_offer_usd_mt"],
                         calculate(c)["classes"]["Handysize"]["nominal"]["minimum_offer_usd_mt"])
        self.assertEqual(c, old)

    def test_matrix_route_failure_not_zero_and_draft_not_inherited(self):
        c=deepcopy(self.case);c["ports"]["load"]["draft_limit_m"]="12"
        a=c["ports"]["load"];b=c["ports"]["discharge"]
        with patch("freight_desk.application.freight_desk.distance",side_effect=ValueError("down")):
            cells=matrix(c,[(a["name"],a["country"])],[("Unknown","Nowhere")],"Handysize",ROOT)
        self.assertIsNone(cells[0]["rate"])
        self.assertTrue(cells[0]["error"])
        with self.assertRaises(ValueError):matrix(c,[("A","X")]*6,[("B","Y")]*5,"Handysize",ROOT)

    def test_matrix_new_port_parameters_used_and_base_frozen(self):
        c=deepcopy(self.case);old=deepcopy(c)
        a=c["ports"]["load"]
        fake={"value":"4320","unit":"NM","source_reference":"test route"}
        override_values={("discharge","C","Z"):{"port_da_usd":"1234","terms":"SHEX0","rate_mt_day":"6000", "time_margin_percent":"24.3"}}
        with patch("freight_desk.application.freight_desk.distance",return_value=fake):
            cells=matrix(c,[(a["name"],a["country"])],[("C","Z")],"Handysize",ROOT,port_overrides=override_values)
        self.assertEqual(c,old)
        derived=cells[0]["result"]["case"]
        self.assertEqual(derived["ports"]["discharge"]["port_da_usd"],"1234")
        self.assertEqual(derived["ports"]["discharge"]["terms"],"SHEX0")
        self.assertEqual(derived["ports"]["discharge"]["time_margin_percent"],"24.3")
        self.assertIsNone(derived["ports"]["discharge"]["draft_limit_m"])
        self.assertEqual(cells[0]["rate"],calculate(derived)["classes"]["Handysize"]["nominal"]["freight_usd_mt"])
        base_indication = calculate(c)["classes"]["Handysize"]["nominal"]["minimum_offer_usd_mt"]
        self.assertEqual(cells[0]["indication_delta"], cells[0]["scenario"]["minimum_offer_usd_mt"] - base_indication)
