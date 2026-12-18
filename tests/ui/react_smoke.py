"""Exercise the compiled React app and FastAPI together in a local browser."""
from pathlib import Path
import json
import os
import re
from secrets import token_hex
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from datetime import datetime
from decimal import Decimal
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from playwright.sync_api import expect, sync_playwright

from freight_desk.calculations.forward_hire import add_months
from freight_desk.catalogs.imports import import_file, initialize


ROOT = Path(__file__).resolve().parents[2]


def assert_aligned_inputs(*inputs):
    positions = []
    for field in inputs:
        expect(field).to_be_visible()
        positions.append(field.bounding_box()["y"])
    assert max(positions) - min(positions) < 1, positions


def seed_reference_choices(database_url):
    source = {"provider": "Smoke fixture", "reference": "Synthetic catalog rows", "edition": "1"}
    with TemporaryDirectory() as temp:
        for dataset, record in (
            ("ports", {"code": "smoke-port", "name": "Test Reference Port", "country": "Indonesia"}),
            ("commodities", {"code": "smoke-cargo", "name": "Test Steel Coils", "kind": "breakbulk"}),
        ):
            path = Path(temp) / f"{dataset}.json"
            path.write_text(json.dumps({"dataset": dataset, "source": source, "records": [record]}), encoding="utf-8")
            import_file(database_url, path, publish=True)


def main():
    database_url = os.environ.get("FREIGHT_DESK_TEST_DATABASE_URL")
    env = os.environ.copy()
    password = None
    if database_url:
        initialize(database_url, ROOT)
        seed_reference_choices(database_url)
        password = token_hex(32)
        env["FREIGHT_DESK_SMOKE_CATALOG_PASSWORD"] = password
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    # Smoke tests use the seeded market cache, independent of today's network availability.
    code = """
import sys
import json
import os
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch
import uvicorn
sys.path.insert(0, 'src')
from freight_desk.api.main import create_app
from freight_desk.calculations.forward_hire import add_months
from freight_desk.sources.fearnpulse import latest_saved
from freight_desk.sources.shipandbunker import market_url
from zoneinfo import ZoneInfo
def bunker(market):
    prices = {
        "Singapore": {"VLSFO": "831.50", "LSMGO": "1090.00"},
        "Houston": {"VLSFO": "734.50", "LSMGO": "1159.50"},
    }
    return {"provider": "Ship & Bunker", "url": market_url(market), "observed_on": "2026-11-27",
            "fetched_at": "2026-11-27T09:00:00+00:00", "prices": prices[market]}
freightx = json.loads(Path("data/market_snapshots/freightx/tc-rates_2026-12-01.json").read_text(encoding="utf-8"))
today = datetime.now(ZoneInfo("Asia/Jakarta")).date()
monthly = {add_months(today, step).isoformat()[:7]: {
    "bid": str(17000 + 500 * step), "offer": str(17500 + 500 * step),
    "usd_day": str(17250 + 500 * step),
} for step in (1, 2, 3)}
freightx["ffa_curve"] = {
    "provider": "FreightX", "source_url": "https://freightx.gr/reports/",
    "observed_on": today.isoformat(), "fetched_at": datetime.now(timezone.utc).isoformat(),
    "series": {"HS7TC": monthly, "S10TC": monthly},
}
with (
    patch('freight_desk.api.main.refresh_report', return_value=freightx),
    patch('freight_desk.api.main.refresh_ifchor', return_value=None),
    patch('freight_desk.api.main.fetch_braemar', return_value=None),
    patch('freight_desk.api.main.latest_report', return_value=freightx),
    patch('freight_desk.application.freight_desk.latest_report', return_value=freightx),
    patch('freight_desk.api.main.fearnpulse_snapshot', return_value=(latest_saved(Path.cwd()), True)),
    patch('freight_desk.api.main.verify_benchmarks', side_effect=OSError),
    patch('freight_desk.api.main.fetch_prices', side_effect=bunker),
    patch('freight_desk.api.main.read_prices', return_value=None),
    patch('freight_desk.api.main.save_prices'),
):
    uvicorn.run(create_app(database_url=os.environ.get('FREIGHT_DESK_TEST_DATABASE_URL'),
                           catalog_password=os.environ.get('FREIGHT_DESK_SMOKE_CATALOG_PASSWORD')),
                host='127.0.0.1', port=int(sys.argv[1]))
"""
    server = subprocess.Popen([sys.executable, "-B", "-c", code, str(port)], cwd=ROOT, env=env)
    try:
        base_url = f"http://127.0.0.1:{port}"
        for _ in range(50):
            try:
                with urlopen(base_url + "/api/v1/health", timeout=2):
                    break
            except OSError:
                if server.poll() is not None:
                    raise RuntimeError("FastAPI process exited.") from None
                time.sleep(.2)
        else:
            raise TimeoutError("FastAPI not ready.")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else None, headless=True)

            def open_page(page):
                page.goto(base_url)

            page = browser.new_page(viewport={"width": 1280, "height": 960})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            open_page(page)
            expect(page).to_have_title("Freight Desk")
            expect(page.get_by_role("heading", name="Freight Desk", exact=True)).to_be_visible()
            calculate = page.get_by_role("button", name="Hitung Freight", exact=True)
            expect(calculate).to_be_enabled(timeout=30000)
            if password:
                for label in ("Pelabuhan muat", "Pelabuhan bongkar"):
                    page.get_by_role("button", name=label, exact=True).click()
                    search = page.get_by_placeholder("Cari pelabuhan atau negara")
                    search.fill("Test Reference Port")
                    port = page.get_by_role("option", name="Test Reference Port, Indonesia · Rute belum tersedia")
                    expect(port).to_be_visible()
                    expect(port).to_be_disabled()
                    search.press("Escape")
                expect(page.get_by_role("radio", name="Dry Bulk", exact=True)).to_be_checked()
                page.get_by_role("radio", name="Breakbulk", exact=True).click()
                expect(page.get_by_role("radio", name="Breakbulk", exact=True)).to_be_checked()
                page.reload()
                expect(page.get_by_role("radio", name="Breakbulk", exact=True)).to_be_checked()
                page.get_by_role("button", name="Komoditas", exact=True).click()
                search = page.get_by_placeholder("Cari komoditas")
                search.fill("Test Steel Coils")
                commodity = page.get_by_role("option", name="Test Steel Coils")
                expect(commodity).to_be_visible()
                expect(commodity).to_be_enabled()
                search.press("Escape")
                page.get_by_role("radio", name="Liquid Bulk", exact=True).click()
                expect(page.get_by_role("radio", name="Liquid Bulk", exact=True)).to_be_checked()
                page.get_by_role("button", name="Komoditas", exact=True).click()
                expect(page.get_by_role("option", name="Amonia")).to_be_visible()
                expect(page.get_by_role("option", name="Test Steel Coils")).to_have_count(0)
                page.get_by_placeholder("Cari komoditas").press("Escape")
                page.get_by_role("radio", name="Dry Bulk", exact=True).click()
                expect(page.get_by_role("radio", name="Dry Bulk", exact=True)).to_be_checked()
                page.get_by_role("button", name="Komoditas", exact=True).click()
                expect(page.get_by_role("option", name="Urea granular")).to_be_visible()
                expect(page.get_by_role("option", name="Amonia")).to_have_count(0)
                page.get_by_placeholder("Cari komoditas").press("Escape")
                expect(page.get_by_label("Stowage factor (m³/MT)")).to_have_value("1,315")
                page.get_by_role("link", name="Katalog", exact=True).click()
                expect(page).to_have_url(base_url + "/katalog")
                page.get_by_label("Password katalog").fill("wrong")
                page.get_by_role("button", name="Buka katalog", exact=True).click()
                expect(page.get_by_role("alert")).to_have_text("Password katalog salah.")
                page.get_by_label("Password katalog").fill(password)
                page.get_by_role("button", name="Buka katalog", exact=True).click()
                catalog = page.get_by_role("region", name="Katalog internal")
                catalog.get_by_role("textbox", name="Cari katalog").fill("Bontang")
                expect(catalog.get_by_text("Bontang", exact=True)).to_be_visible()
                catalog.get_by_role("button", name="Komoditas").click()
                catalog.get_by_role("textbox", name="Cari katalog").fill("Amonia")
                expect(catalog.get_by_text("Amonia", exact=True)).to_be_visible()
                page.reload()
                expect(catalog).to_be_visible()
                page.get_by_role("button", name="Kunci katalog", exact=True).click()
                expect(page.get_by_label("Password katalog")).to_be_visible()
                expect(catalog).to_have_count(0)
                page.get_by_role("link", name="Freight Desk", exact=True).click()
                expect(calculate).to_be_enabled(timeout=30000)
            history = page.get_by_role("complementary", name="Riwayat kasus")
            expect(history.get_by_text("Draf", exact=True)).to_be_visible()
            expect(page.get_by_text("FreightX · HS7TC", exact=False)).to_be_visible()
            expect(page.get_by_role("link", name=re.compile(r"FreightX · HS7TC"))).to_have_attribute("href", "https://freightx.gr/reports/")
            expect(page.get_by_label("Muatan nominal (MT)", exact=True)).to_have_value("30.000")
            expect(page.get_by_label("Kapasitas muat harian (MT/hari)", exact=True)).to_have_value("5.000")
            expect(page.get_by_label("Kapasitas bongkar harian (MT/hari)", exact=True)).to_have_value("5.000")
            port_costs = page.get_by_label("Biaya pelabuhan (USD)", exact=True)
            expect(port_costs.nth(0)).to_have_value("100.000")
            expect(port_costs.nth(1)).to_have_value("100.000")
            for width in (1024, 1280, 1440):
                page.set_viewport_size({"width": width, "height": 960})
                assert_aligned_inputs(
                    page.get_by_label("Kapasitas muat harian (MT/hari)", exact=True), port_costs.nth(0),
                    page.get_by_label("Kapasitas bongkar harian (MT/hari)", exact=True), port_costs.nth(1),
                )
                assert_aligned_inputs(
                    page.get_by_label("Harga VLSFO (USD/MT)", exact=True),
                    page.get_by_label("Harga LSMGO (USD/MT)", exact=True),
                    page.get_by_label("Waktu tambahan untuk bunkering (hari) (opsional)", exact=True),
                )
            page.set_viewport_size({"width": 1280, "height": 960})
            specifications = page.get_by_text("Spesifikasi dan konsumsi bahan bakar", exact=True)
            specifications.click()
            expect(page.get_by_label("Volume palka (m³)", exact=True)).to_have_value("47.125")
            for label, value in (
                ("Summer draft (m) (opsional)", "10,5"),
                ("TPC (MT/cm) (opsional)", "49,0"),
                ("VLSFO saat berlayar (MT/hari)", "18,0"),
                ("LSMGO saat berlayar (MT/hari)", "0,1"),
                ("VLSFO di pelabuhan (MT/hari)", "0,0"),
                ("LSMGO di pelabuhan (MT/hari)", "2,8"),
                ("Alokasi bunker di kapal (MT) (opsional)", "1.700,0"),
            ):
                expect(page.get_by_label(label, exact=True)).to_have_value(value)
            specifications.click()
            bunker_price = page.get_by_label("Harga VLSFO (USD/MT)", exact=True)
            expect(bunker_price).to_have_value("831,5")
            bunker_price.fill("1.021,7")
            bunker_price.press("Tab")
            expect(bunker_price).to_have_value("1.021,7")
            bunker_price.fill("831.5")
            bunker_price.press("Tab")
            expect(bunker_price).to_have_value("831,5")
            expect(page.get_by_label("Harga LSMGO (USD/MT)", exact=True)).to_have_value("1.090,0")
            expect(page.get_by_role("textbox", name="Nama kasus")).to_have_count(0)
            expect(page.get_by_text("Handysize (USD/hari)", exact=True)).to_have_css("font-weight", "700")
            expect(page.get_by_label("Supramax (USD/hari)", exact=True)).not_to_be_visible()
            expect(page.get_by_label("Awal jadwal di pelabuhan muat (UTC)")).to_have_count(0)
            expect(page.get_by_text("Fixture kapal", exact=True)).to_have_count(0)
            page.get_by_role("button", name="Pelabuhan bongkar", exact=True).click()
            page.get_by_placeholder("Cari pelabuhan atau negara").fill("Zhanjiang")
            page.get_by_role("option", name="Zhanjiang, China").click()
            expect(page.get_by_text("FreightX · HS5_38", exact=False)).to_be_visible()
            cargo = page.get_by_label("Muatan nominal (MT)", exact=True)
            pending_requests = []
            page.on("request", lambda request: pending_requests.append(request.post_data_json)
                    if request.url.endswith("/cases/vessel-screen") else None)
            cargo.focus()
            cargo.fill("")
            expect(calculate).to_be_disabled()
            page.wait_for_timeout(350)  # Wait past the capacity preview debounce.
            assert pending_requests == []
            with page.expect_request("**/api/v1/cases/vessel-screen") as refreshed:
                cargo.fill("45.000")
                cargo.press("Tab")
            assert refreshed.value.post_data_json["case"]["capacity_policy"] == "CAP.2"
            assert refreshed.value.post_data_json["edits"]["cargo_mt"] == "45000"
            expect(page.get_by_text("FreightX · S11TC", exact=False)).to_be_visible()
            expect(page.get_by_label("Supramax (USD/hari)", exact=True)).to_have_value("22.977")
            expect(page.get_by_text("Supramax (USD/hari)", exact=True)).to_have_css("font-weight", "700")
            cargo.fill("55000")
            cargo.press("Tab")
            expect(page.get_by_text("Ultramax (USD/hari)", exact=True)).to_have_css("font-weight", "700")
            expect(page.get_by_role("heading", name="Commercial Brief", exact=True)).to_have_count(0)
            cargo.fill("60000")
            cargo.press("Tab")
            expect(page.get_by_text("Muatan maksimum tidak muat", exact=False)).to_be_visible()
            expect(calculate).to_be_disabled()
            cargo.fill("55000")
            cargo.press("Tab")
            tolerance = page.get_by_label("Toleransi muatan (%)", exact=True)
            tolerance.fill("0")
            tolerance.press("Tab")
            expect(page.get_by_text("Supramax (USD/hari)", exact=True)).to_have_css("font-weight", "700")
            tolerance.fill("10")
            tolerance.press("Tab")
            cargo.focus()
            cargo.fill("30000")
            cargo.press("Tab")
            expect(page.get_by_text("FreightX · HS5_38", exact=False)).to_be_visible()
            page.get_by_role("button", name="Kasus baru").click()
            expect(page.get_by_text("FreightX · HS7TC", exact=False)).to_be_visible()
            expect(page.get_by_role("banner").get_by_role("button", name="Ubah nama kasus")).to_have_count(0)
            history.get_by_role("button", name="Ubah nama kasus").click()
            rename = history.get_by_role("textbox", name="Nama kasus")
            assert rename.bounding_box()["width"] <= 193
            rename.fill("Draft Mundra")
            page.get_by_role("textbox", name="Nama kasus").press("Enter")
            expect(history.get_by_text("Draft Mundra", exact=True)).to_be_visible()
            distance = page.get_by_label("Jarak laut (NM)", exact=True)
            distance.focus()
            distance.fill("4015.8396")
            distance.press("Tab")
            expect(distance).to_have_value("4.015")
            # An open tab can outlive a build that removes the old lazy brief chunk.
            page.route("**/assets/brief-content-*.js", lambda route: route.abort())
            with page.expect_request("**/api/v1/evaluate") as calculation:
                calculate.click()
            assert calculation.value.post_data_json["edits"]["distance_nm"] == "4015.8396"
            expect(page.get_by_role("heading", name="Commercial Brief", exact=True)).to_be_visible()
            expect(page.get_by_text("Analisis komersial", exact=True)).to_be_visible()
            card = page.get_by_role("article", name="Ringkasan Commercial Brief")
            expect(card.get_by_text("Bontang, Indonesia → Mundra, India", exact=True)).to_be_visible()
            expect(card.get_by_text("Indikasi freight", exact=True)).to_be_visible()
            indication_row = page.get_by_role("row").filter(
                has=page.get_by_role("rowheader", name="Indikasi freight", exact=True)
            )
            expect(indication_row.get_by_role("cell", name="Urea granular", exact=True)).to_be_visible()
            indication_amount = indication_row.get_by_role("cell").nth(3)
            expect(indication_amount).to_have_text(re.compile(r"^\d[\d.]*,\d{2}$"))
            expect(card.get_by_text(f"{indication_amount.inner_text()} USD/MT", exact=True)).to_be_visible()
            expect(card.get_by_text("4.015 NM", exact=False)).to_be_visible()
            expect(card.locator("dl").first.locator("dt")).to_have_count(6)
            expect(card.get_by_text("Quantity", exact=True)).to_be_visible()
            expect(card.get_by_text("30.000 MT", exact=True)).to_be_visible()
            expect(card.get_by_text("Kapasitas muat harian", exact=True)).to_be_visible()
            expect(card.get_by_text("Kapasitas bongkar harian", exact=True)).to_be_visible()
            expect(card.get_by_text("Handysize", exact=True)).to_be_visible()
            expect(card.get_by_text("Supramax", exact=True)).to_have_count(0)
            expect(card.get_by_text("Utilisasi ruang palka", exact=False)).to_have_count(0)
            page.get_by_text("Rincian biaya dan toleransi", exact=True).click()
            expect(page.get_by_text("Utilisasi ruang palka", exact=False)).to_be_visible()
            expect(page.get_by_role("term").filter(has_text="Berlayar (hari)")).to_be_visible()
            expect(page.get_by_role("term").filter(has_text="Operasi muat (hari)")).to_be_visible()
            expect(page.get_by_text("Tarif sewa (USD/hari)", exact=True)).to_be_visible()
            expect(page.get_by_text("Middle East → West Coast India", exact=False)).to_be_visible()
            expect(page.get_by_role("cell", name="45.000", exact=True)).to_be_visible()
            expect(page.get_by_text("Asal berbeda", exact=True).first).to_be_visible()
            expect(history.get_by_role("button", name="Buka kasus Draft Mundra")).to_be_visible()
            vessel = page.get_by_role("combobox", name="Kelas kapal")
            vessel.press("Space")
            page.get_by_role("option", name="Supramax", exact=True).click()
            expect(card.get_by_text("Supramax", exact=True)).to_be_visible()
            expect(card.get_by_text("Handysize", exact=True)).to_have_count(0)
            expect(card.get_by_text("Jika memakai", exact=False)).to_have_count(0)
            vessel.press("Space")
            page.get_by_role("option", name="Ultramax", exact=True).click()
            expect(card.get_by_text("Ultramax", exact=True)).to_be_visible()
            ultramax_hire = page.get_by_label("Ultramax (USD/hari)", exact=True)
            expect(ultramax_hire).to_have_value("22.977")
            ultramax_hire.fill("21000")
            ultramax_hire.press("Tab")
            expect(ultramax_hire).to_have_value("21.000")
            with page.expect_response("**/api/v1/evaluate") as ultramax_calculation:
                calculate.click()
            nominal = ultramax_calculation.value.json()["result"]["classes"]["Ultramax"]["nominal"]
            assert nominal["hire_rate_usd_day"] == "21000"
            expect(card.get_by_text("Ultramax", exact=True)).to_be_visible()
            with page.expect_request("**/api/v1/matrix") as ultramax_matrix:
                page.get_by_text("Spread Matrix", exact=True).click()
            assert ultramax_matrix.value.post_data_json["family"] == "Ultramax"
            expect(page.get_by_role("button", name="Download matrix")).to_be_visible()
            with page.expect_download() as ultramax_package:
                page.get_by_role("button", name="Download kasus", exact=True).click()
            ultramax_file = ultramax_package.value.path()
            assert json.loads(ultramax_file.read_text(encoding="utf-8"))["case"]["vessel_choice"] == "Ultramax"
            page.get_by_text("Spread Matrix", exact=True).click()
            expect(history.get_by_role("listitem")).to_have_count(1)
            page.get_by_role("button", name="Ubah nama kasus").click()
            page.get_by_role("textbox", name="Nama kasus", exact=True).fill("Penawaran Mundra")
            page.get_by_role("button", name="Simpan nama").click()
            expect(history.get_by_role("button", name="Buka kasus Penawaran Mundra")).to_be_visible()
            page.get_by_role("button", name="Pelabuhan bongkar", exact=True).click()
            page.get_by_placeholder("Cari pelabuhan atau negara").fill("Hai Phong")
            page.get_by_role("option", name="Hai Phong, Vietnam").click()
            expect(page.get_by_text("FreightX · HS7TC", exact=False)).to_be_visible()
            expect(history.get_by_text("Draf", exact=True)).to_be_visible()
            expect(history.get_by_role("button", name="Download kasus Penawaran Mundra")).to_have_count(0)
            page.get_by_role("button", name="Laytime terms").first.click()
            page.get_by_placeholder("Cari kode laytime terms").fill("THEX3")
            page.get_by_role("option", name="THEX3", exact=False).click()
            page.get_by_role("combobox", name="Hitung waktu berdasarkan").first.press("Space")
            page.get_by_role("option", name="Kalender operasi").press("Enter")
            expect(page.get_by_label("Awal jadwal di pelabuhan muat (UTC)")).to_be_visible()
            page.get_by_text("Jam kerja mingguan", exact=True).click()
            page.get_by_role("checkbox", name="Atur jam kerja per hari").check()
            expect(page.get_by_role("button", name="Tambah interval Senin", exact=True)).to_be_disabled()
            page.get_by_role("button", name="Tambah interval Jumat", exact=True).click()
            page.get_by_role("button", name="Hapus interval Jumat 1", exact=True).click()
            expect(page.get_by_role("button", name="Hapus interval Jumat 1", exact=True)).to_have_count(0)
            page.get_by_text("Biaya tambahan", exact=True).click()
            page.get_by_role("button", name="Tambah biaya", exact=True).click()
            remove_cost = page.get_by_role("button", name="Hapus biaya Biaya lain", exact=True)
            expect(remove_cost).to_be_visible()
            assert remove_cost.bounding_box()["width"] <= 36
            remove_cost.click()
            expect(remove_cost).to_have_count(0)
            file = ROOT / "tests/fixtures/fd3_bontang_hai_phong.json"
            with page.expect_response("**/api/v1/cases/import"):
                page.locator('input[type="file"]').set_input_files(str(file))
            expect(page.get_by_role("button", name="Pelabuhan bongkar", exact=True)).to_contain_text("Hai Phong")
            calculate.click()
            expect(page.get_by_role("heading", name="Commercial Brief", exact=True)).to_be_visible()
            expect(card.get_by_text("Surplus / defisit", exact=True)).to_be_visible()
            expect(card.get_by_text("29.688 MT", exact=True)).to_be_visible()
            expect(card.get_by_text("Indikasi untuk 29.000 MT.", exact=True)).to_be_visible()
            expect(card.get_by_text("Toleransi +8% (31.320 MT) melebihi kapasitas kapal.", exact=True)).to_be_visible()
            page.get_by_text("Analisis komersial", exact=True).click()
            expect(page.get_by_role("heading", name="Dampak tarif jual", exact=True)).to_be_visible()
            page.get_by_text("Analisis komersial", exact=True).click()
            page.get_by_text("Sumber dan waktu", exact=True).click()
            expect(page.get_by_text("Fearnpulse terakhir diambil:", exact=False)).to_be_visible()
            page.get_by_text("Sumber dan waktu", exact=True).click()
            with page.expect_download() as dl:
                page.get_by_role("button", name="Download brief", exact=True).click()
            brief = dl.value.path().read_text(encoding="utf-8")
            assert brief.count("\n## ") == 6
            assert "Bontang, Indonesia → Hai Phong, Vietnam" in brief
            assert "| Indikasi freight |" in brief
            with page.expect_download() as bundle:
                page.get_by_role("button", name="Download kasus", exact=True).click()
            assert bundle.value.suggested_filename.endswith(".json")
            page.get_by_text("Spread Matrix", exact=True).click()
            expect(page.get_by_role("button", name="Download matrix")).to_be_visible()
            matrix = page.locator("section").filter(has=page.get_by_text("Spread Matrix", exact=True))
            matrix.get_by_role("button", name="Pelabuhan bongkar").click()
            page.get_by_placeholder("Cari pelabuhan atau negara").fill("Mundra")
            page.get_by_role("option", name="Mundra, India").click()
            page.keyboard.press("Escape")
            expect(matrix.get_by_role("button", name="Hapus Mundra, India")).to_be_visible()
            matrix.get_by_role("button", name="Hapus Mundra, India").click()
            expect(matrix.get_by_role("button", name="Hapus Mundra, India")).to_have_count(0)
            expect(history.get_by_role("listitem")).to_have_count(2)
            expect(history.get_by_role("listitem").first).to_contain_text("Bontang → Hai Phong")
            saved_url = page.url
            assert saved_url.startswith(base_url + "/fd_")
            reload_requests = []
            page.on("request", lambda request: reload_requests.append(request.url))
            with page.expect_response("**/api/v1/cases/refresh-market") as refreshed:
                page.reload()
            assert refreshed.value.headers["cache-control"] == "no-store"
            expect(calculate).to_be_enabled(timeout=30000)
            assert page.url == saved_url
            assert not any(url.endswith(("/cases/default", "/evaluate")) for url in reload_requests)
            expect(card.get_by_text("Surplus / defisit", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="Pelabuhan bongkar", exact=True)).to_contain_text("Hai Phong")
            expect(history.get_by_role("listitem")).to_have_count(2)
            def simulate_new_market_price(route):
                response = route.fetch()
                payload = response.json()
                payload["prices_changed"] = True
                route.fulfill(response=response, json=payload)

            page.route("**/api/v1/cases/refresh-market", simulate_new_market_price, times=1)
            with page.expect_response("**/api/v1/cases/refresh-market"):
                page.reload()
            expect(calculate).to_be_enabled(timeout=30000)
            expect(page.get_by_text("Tarif pasar berubah.", exact=False)).to_be_visible()
            expect(card).to_have_count(0)
            expect(history.get_by_role("listitem")).to_have_count(2)
            calculate.click()
            expect(calculate).to_be_enabled(timeout=30000)
            assert page.url == saved_url
            expect(history.get_by_role("listitem")).to_have_count(2)
            page.get_by_role("button", name="Kasus baru").click()
            expect(calculate).to_be_enabled(timeout=30000)
            draft_url = page.url
            assert draft_url != saved_url
            page.get_by_role("button", name="Pelabuhan muat", exact=True).click()
            page.get_by_placeholder("Cari pelabuhan atau negara").fill("Barranquilla")
            page.get_by_role("option", name="Barranquilla, Colombia").click()
            expect(page.get_by_role("link", name="Ship & Bunker Houston")).to_be_visible(timeout=15000)
            expect(page.get_by_label("Harga VLSFO (USD/MT)", exact=True)).to_have_value("734,5")
            expect(page.get_by_text("FreightX · HS7TC", exact=False)).to_be_visible()
            page.get_by_role("button", name="Pelabuhan bongkar", exact=True).click()
            page.get_by_placeholder("Cari pelabuhan atau negara").fill("Jorf Lasfar")
            page.get_by_role("option", name="Jorf Lasfar, Morocco").click()
            expect(page.get_by_text("FreightX · HS7TC", exact=False)).to_be_visible(timeout=15000)
            expect(page.get_by_label("Handysize (USD/hari)", exact=True)).to_have_value("19.761")
            cargo.focus()
            cargo.fill("32500")
            cargo.press("Tab")
            expect(cargo).to_have_value("32.500")
            saved_id = saved_url.rsplit("/", 1)[-1]
            page.evaluate("""id => {
                const key = 'freight-desk.history.v1.' + id;
                const saved = localStorage.getItem(key);
                if (!saved) throw new Error('Expected case in Freight Desk history');
                localStorage.setItem('pilog.freight-history.v1.' + id, saved);
                localStorage.removeItem(key);
            }""", saved_id)
            with page.expect_response("**/api/v1/cases/refresh-market") as refreshed:
                page.reload()
            assert refreshed.value.ok
            expect(calculate).to_be_enabled(timeout=30000)
            assert page.url == draft_url
            expect(cargo).to_have_value("32.500")
            expect(page.get_by_role("button", name="Pelabuhan bongkar", exact=True)).to_contain_text("Jorf Lasfar")
            expect(page.get_by_label("Harga VLSFO (USD/MT)", exact=True)).to_have_value("734,5")
            expect(history.get_by_role("listitem")).to_have_count(3)
            expect(history.get_by_text("Draf", exact=True)).to_be_visible()
            page.route("**/api/v1/evaluate", lambda route: route.abort())
            history.get_by_role("button", name="Buka kasus Bontang → Hai Phong").click()
            expect(page.get_by_role("button", name="Download brief", exact=True)).to_be_visible()
            assert page.url == saved_url
            page.set_viewport_size({"width": 390, "height": 844})
            history.get_by_role("button", name="Riwayat kasus").click()
            page.route("**/api/v1/cases/export", lambda route: route.abort())
            with page.expect_download() as saved:
                history.get_by_role("button", name="Download kasus Penawaran Mundra").click()
            page.locator('input[type="file"]').set_input_files(str(saved.value.path()))
            expect(page.get_by_role("button", name="Pelabuhan bongkar", exact=True)).to_contain_text("Mundra, India")
            expect(page.get_by_label("Jarak laut (NM)", exact=True)).to_have_value("4.015")
            expect(history.get_by_role("listitem").first.get_by_text("Penawaran Mundra", exact=True)).to_be_visible()
            page.once("dialog", lambda dialog: dialog.accept())
            history.get_by_role("button", name="Hapus riwayat Bontang → Hai Phong").click()
            expect(history.get_by_role("listitem")).to_have_count(2)
            assert page.evaluate("id => localStorage.getItem('pilog.freight-history.v1.' + id)", saved_id) is None
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            ammonia_page = browser.new_page(viewport={"width": 1280, "height": 960})
            ammonia_page.on("pageerror", lambda error: errors.append(str(error)))
            open_page(ammonia_page)
            ammonia_page.get_by_role("radio", name="Liquid Bulk", exact=True).click()
            expect(ammonia_page.get_by_role("radio", name="Liquid Bulk", exact=True)).to_be_checked()
            ammonia_cargo = ammonia_page.get_by_label("Muatan nominal (MT)", exact=True)
            expect(ammonia_cargo).to_have_value("3.000")
            expect(ammonia_cargo).to_have_attribute("aria-required", "true")
            ammonia_cargo.fill("5000")
            ammonia_cargo.press("Tab")
            expect(ammonia_page.get_by_label("Handy SR (USD/hari)", exact=True)).to_be_visible()
            expect(ammonia_page.get_by_label("Handy SR (USD/hari)", exact=True)).to_have_value("32.667")
            expect(ammonia_page.get_by_text("Profil kapal · MT Nashwan", exact=True)).to_be_visible()
            expect(ammonia_page.get_by_label("SR (USD/hari)", exact=True)).to_have_count(0)
            ammonia_cargo.fill("3000")
            ammonia_cargo.press("Tab")
            expect(ammonia_page.get_by_label("SR (USD/hari)", exact=True)).to_be_visible()
            expect(ammonia_page.get_by_label("SR (USD/hari)", exact=True)).to_have_value("19.667")
            expect(ammonia_page.get_by_label("Tarif jual freight (USD/MT) (opsional)", exact=True)).to_have_value("")
            stowage = ammonia_page.get_by_label("Stowage factor (m³/MT)", exact=True)
            expect(stowage).to_have_count(0)
            density = ammonia_page.get_by_label("Densitas NH₃ (MT/m³)", exact=True)
            expect(density).to_have_value("0,6814")
            expect(density).to_be_editable()
            density.fill("0,67")
            density.press("Tab")
            expect(density).to_have_value("0,67")
            density.fill("0,6814")
            density.press("Tab")
            for label in ("Basis voyage", "Sumber quotation", "Tanggal quotation", "Metode transfer",
                          "Kompatibilitas terminal", "Konsumsi selama di pelabuhan", "Waktu bunkering"):
                expect(ammonia_page.get_by_label(label, exact=True)).to_have_count(0)
            ammonia_page.get_by_label("SR (USD/hari)", exact=True).fill("16000")
            ammonia_page.get_by_text("Spesifikasi dan konsumsi bahan bakar", exact=True).click()
            expect(ammonia_page.get_by_label("Volume tangki (m³) (opsional)", exact=True)).to_have_value("5.657,73")
            expect(ammonia_page.get_by_label("Volume palka (m³)", exact=True)).to_have_count(0)
            expect(ammonia_page.get_by_label("Kecepatan ballast (knot)", exact=False)).to_have_count(0)
            expect(ammonia_page.get_by_role("button", name="Laytime terms", exact=True)).to_have_count(2)
            margins = ammonia_page.get_by_label("Margin waktu (%) (opsional)", exact=True)
            expect(margins.first).to_have_value("0")
            expect(margins.last).to_have_value("0")
            expect(ammonia_page.get_by_label("Kapasitas muat harian (MT/hari)", exact=True)).to_have_value("5.000")
            expect(ammonia_page.get_by_label("Biaya pelabuhan (USD)", exact=True).first).to_have_value("100.000")
            draft = ammonia_page.get_by_label("Batas draft (m) (opsional)", exact=True)
            expect(draft).to_have_count(2)
            expect(draft.first).to_have_value("")
            expect(draft.first).to_have_attribute("placeholder", "Belum ada data")
            expect(draft.first).to_have_accessible_description("Draft maksimum yang diizinkan pelabuhan.")
            draft_cargo = ammonia_page.get_by_label("Maksimum muatan sesuai draft (MT) (opsional)", exact=True)
            expect(draft_cargo).to_have_count(0)
            draft.first.fill("7,4")
            expect(draft_cargo).to_be_visible()
            draft_cargo.fill("3600")
            draft.first.fill("7,5")
            expect(draft_cargo).to_have_value("")
            expect(ammonia_page.get_by_label("Waktu tunggu (hari) (opsional)", exact=True).first).to_have_value("0,0")
            for index, (side, rate) in enumerate((("muat", "3000"), ("bongkar", "2000"))):
                ammonia_page.get_by_label(f"Kapasitas {side} harian (MT/hari)", exact=True).fill(rate)
                ammonia_page.get_by_label("Biaya pelabuhan (USD)", exact=True).nth(index).fill("20000")
            with ammonia_page.expect_response("**/api/v1/evaluate") as ammonia_result:
                ammonia_page.get_by_role("button", name="Hitung Freight", exact=True).click()
            assert ammonia_result.value.ok
            nominal = ammonia_result.value.json()["result"]["classes"]["SR"]["nominal"]
            assert set(nominal["legs"]) == {"laden"}
            assert Decimal(nominal["port_times"]["load"]["operation_days"]) == Decimal(1)
            gas_card = ammonia_page.get_by_role("article", name="Ringkasan Commercial Brief")
            expect(gas_card).to_contain_text("3.778 MT")
            expect(gas_card).to_contain_text("Estimasi awal")
            expect(gas_card.locator("dl").first.locator("dt")).to_have_text([
                "Kelas kapal", "Quantity", "Kapasitas muat harian", "Kapasitas bongkar harian",
                "Durasi voyage", "Batas atas muatan estimasi",
            ])
            expect(ammonia_page.get_by_role("rowheader", name="Indikasi freight")).to_be_visible()
            ammonia_page.get_by_text("Rincian biaya dan toleransi", exact=True).click()
            expect(ammonia_page.get_by_role("term").filter(has_text="Berlayar (hari)")).to_be_visible()
            expect(ammonia_page.get_by_role("term").filter(has_text="Operasi muat (hari)")).to_be_visible()
            expect(ammonia_page.get_by_text("Tarif sewa (USD/hari)", exact=True)).to_be_visible()
            expect(ammonia_page.locator("p").filter(has_text="Muatan baru memakai")).to_contain_text(
                "79,4% dari volume tangki pakai. Heel belum terverifikasi. Sisa terhadap batas estimasi 778 MT"
            )
            expect(ammonia_page.get_by_role("cell", name="Laut bermuatan", exact=True)).to_be_visible()
            expect(ammonia_page.get_by_role("cell", name="Ballast kembali", exact=True)).to_have_count(0)
            with ammonia_page.expect_response("**/api/v1/matrix") as ammonia_matrix:
                ammonia_page.get_by_text("Spread Matrix", exact=True).click()
            assert ammonia_matrix.value.ok
            assert set(ammonia_matrix.value.json()[0]["scenario"]["legs"]) == {"laden"}
            assert ammonia_matrix.value.json()[0]["comparable"] is False
            expect(ammonia_page.get_by_role("button", name="Download matrix")).to_be_visible()
            gas_vessel = ammonia_page.get_by_role("combobox", name="Kelas kapal")
            gas_vessel.press("Space")
            with ammonia_page.expect_response("**/api/v1/evaluate") as alternate_gas:
                ammonia_page.get_by_role("option", name="Handy SR", exact=True).click()
            assert alternate_gas.value.json()["result"]["vessel_class"] == "Handy SR"
            expect(ammonia_page.get_by_role("article", name="Ringkasan Commercial Brief").get_by_text("Handy SR", exact=True)).to_be_visible()
            ammonia_cargo.fill("5000")
            ammonia_cargo.press("Tab")
            ammonia_page.get_by_role("button", name="Hitung Freight", exact=True).click()
            gas_vessel.press("Space")
            expect(ammonia_page.get_by_role("option", name="SR · Tidak memenuhi kapasitas", exact=True)).to_be_disabled()
            ammonia_page.keyboard.press("Escape")
            ammonia_page.get_by_role("radio", name="Dry Bulk", exact=True).click()
            expect(ammonia_page.get_by_role("radio", name="Dry Bulk", exact=True)).to_be_checked()
            expect(stowage).to_be_enabled()
            expect(stowage).to_have_value("1,315")

            older_gas = ammonia_result.value.json()["case"]
            older_gas["cargo_mt"] = "5000"
            older_gas["gas"]["voyage_scope"] = "round_trip"
            older_gas["profile_source"]["document_version"] = "GAS.2"
            older_gas["profile_source"]["vessels"]["Handy SR"] = "Navigator Yauza"
            handy = older_gas["profiles"]["Handy SR"]
            for key in ("dwt_mt", "ammonia_cargo_limit_mt", "summer_draft_m", "ballast_speed_knots",
                        "speed_knots", "sea_vlsfo_mt_day", "sea_lsmgo_mt_day", "ballast_vlsfo_mt_day",
                        "ballast_lsmgo_mt_day", "port_vlsfo_mt_day", "port_lsmgo_mt_day"):
                handy[key] = None
            handy["tank_m3"] = "22000"
            older_gas["ports"]["load"]["port_da_usd"] = None
            older_gas["sources"].pop("ports.load.port_da_usd")
            older_gas["case_id"] = "fd_" + "a" * 32
            ammonia_page.evaluate("""data => localStorage.setItem('pilog.freight-draft.v1.' + data.case_id,
                JSON.stringify({case: data, edits: {}, resultVisible: false}))""", older_gas)
            with ammonia_page.expect_response("**/api/v1/cases/refresh-market") as resumed:
                ammonia_page.goto(base_url + "/" + older_gas["case_id"])
            assert resumed.value.ok
            expect(ammonia_page.get_by_text("Profil kapal · MT Nashwan", exact=True)).to_be_visible()
            expect(ammonia_page.get_by_label("Biaya pelabuhan (USD)", exact=True).first).to_have_value("100.000")
            expect(ammonia_page.get_by_label("Kapasitas muat harian (MT/hari)", exact=True)).to_have_value("3.000")
            with ammonia_page.expect_response("**/api/v1/evaluate") as refreshed_gas:
                ammonia_page.get_by_role("button", name="Hitung Freight", exact=True).click()
            assert refreshed_gas.value.ok
            one_way = refreshed_gas.value.json()
            assert one_way["forked"] and one_way["case"]["case_id"] != older_gas["case_id"]
            assert set(one_way["result"]["classes"]["Handy SR"]["nominal"]["legs"]) == {"laden"}

            legacy_page = browser.new_page()
            legacy_page.on("pageerror", lambda error: errors.append(str(error)))
            open_page(legacy_page)
            legacy_calculate = legacy_page.get_by_role("button", name="Hitung Freight", exact=True)
            expect(legacy_calculate).to_be_enabled(timeout=30000)
            with legacy_page.expect_response("**/api/v1/cases/import"):
                legacy_page.locator('input[type="file"]').set_input_files(str(file))
            legacy_calculate.click()
            legacy_card = legacy_page.get_by_role("article", name="Ringkasan Commercial Brief")
            expect(legacy_card.get_by_text("Handysize", exact=True)).to_be_visible()
            legacy_url = legacy_page.url
            legacy_page.get_by_role("combobox", name="Kelas kapal").press("Space")
            expect(legacy_page.get_by_role("option")).to_have_text(["Handysize", "Supramax", "Ultramax"])
            legacy_page.get_by_role("option", name="Ultramax", exact=True).click()
            expect(legacy_card.get_by_text("Ultramax", exact=True)).to_be_visible()
            assert legacy_page.url != legacy_url
            legacy_history = legacy_page.get_by_role("complementary", name="Riwayat kasus")
            expect(legacy_history.get_by_role("listitem")).to_have_count(2)
            legacy_history.get_by_role("listitem").filter(has_text="Handysize").get_by_role(
                "button", name="Buka kasus Bontang → Hai Phong").click()
            assert legacy_page.url == legacy_url
            expect(legacy_card.get_by_text("Handysize", exact=True)).to_be_visible()
            with legacy_page.expect_response("**/api/v1/cases/import"):
                legacy_page.locator('input[type="file"]').set_input_files(str(ultramax_file))
            expect(legacy_page.get_by_label("Ultramax (USD/hari)", exact=True)).to_have_value("21.000")
            legacy_calculate.click()
            expect(legacy_card.get_by_text("Ultramax", exact=True)).to_be_visible()

            domestic_page = browser.new_page()
            domestic_page.on("pageerror", lambda error: errors.append(str(error)))
            open_page(domestic_page)
            for side, city in (("muat", "Surabaya"), ("bongkar", "Makassar")):
                domestic_page.get_by_role("button", name=f"Pelabuhan {side}", exact=True).click()
                domestic_page.get_by_placeholder("Cari pelabuhan atau negara").fill(city)
                with domestic_page.expect_response("**/api/v1/cases/route") as changed:
                    domestic_page.get_by_role("option", name=f"{city}, Indonesia", exact=True).click()
                assert changed.value.ok
            assert changed.value.json()["case"]["sources"]["distance_nm"]["value"] == "442.42"
            expect(domestic_page.get_by_label("Jarak laut (NM)", exact=True)).to_have_value("442")
            forward_page = browser.new_page(viewport={"width": 1280, "height": 960})
            forward_page.on("pageerror", lambda error: errors.append(str(error)))
            open_page(forward_page)
            calculate_forward = forward_page.get_by_role("button", name="Hitung Freight", exact=True)
            expect(calculate_forward).to_be_enabled(timeout=30000)
            calculate_forward.click()
            freight_curve = forward_page.get_by_role("region", name="Freight berdasarkan FFA", exact=True)
            hire_curve = forward_page.get_by_role("region", name="Hire Rate berdasarkan FFA", exact=True)
            curves = ((freight_curve, "Freight", "USD/MT"), (hire_curve, "Hire Rate", "USD/hari"))
            for curve, label, unit in curves:
                chart = curve.get_by_role("img", name=f"{label} bulanan ({unit})", exact=True)
                expect(chart).to_be_visible()
                expect(chart.locator("polygon[class*='fill-emerald']")).to_have_count(2)
                expect(chart.locator("polygon[class*='fill-rose']")).to_have_count(2)
                expect(chart.locator("circle")).to_have_count(0)
                expect(curve.get_by_text("Acuan", exact=True)).to_have_count(0)
                expect(curve.get_by_role("row")).to_have_count(13)
                expect(curve.get_by_role("columnheader")).to_have_text(["Bulan", f"{label} ({unit})", "Sumber batas"])
                assert chart.bounding_box()["height"] >= 220
                assert curve.get_by_role("table").evaluate("(table) => table.parentElement.clientHeight >= table.offsetHeight")
                assert curve.get_by_role("table").evaluate("(table) => table.parentElement.scrollWidth <= table.parentElement.clientWidth")
                assert curve.locator("tr[aria-current=true]").count() == 0
            desktop_freight = freight_curve.bounding_box()
            desktop_hire = hire_curve.bounding_box()
            assert abs(desktop_freight["y"] - desktop_hire["y"]) < 1
            assert desktop_freight["x"] + desktop_freight["width"] < desktop_hire["x"]
            assert abs(desktop_freight["width"] - desktop_hire["width"]) < 1
            hire_range = "18.000,00–18.500,00"
            expect(hire_curve.get_by_role("cell", name=hire_range, exact=True)).to_be_visible()
            expect(freight_curve.get_by_role("cell", name=hire_range, exact=True)).to_have_count(0)
            expect(forward_page.get_by_text("Braemar belum tersedia.", exact=True)).to_be_visible()
            assert forward_page.evaluate("""async () => {
                await document.fonts.ready;
                return [...document.fonts].some(face =>
                    face.family.includes('Plus Jakarta Sans Variable') && face.status === 'loaded');
            }""")
            forward_page.set_viewport_size({"width": 390, "height": 844})
            for curve, _, _ in curves:
                expect(curve.get_by_role("img")).to_have_attribute("viewBox", re.compile(r" 220$"))
                assert curve.bounding_box()["width"] <= 390
            mobile_freight = freight_curve.bounding_box()
            mobile_hire = hire_curve.bounding_box()
            assert abs(mobile_freight["x"] - mobile_hire["x"]) < 1
            assert mobile_freight["y"] + mobile_freight["height"] < mobile_hire["y"]
            assert forward_page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            forward_page.set_viewport_size({"width": 1280, "height": 960})
            laycan = add_months(datetime.now(ZoneInfo("Asia/Jakarta")).date(), 2).isoformat()
            forward_page.get_by_label("Tanggal awal laycan (opsional)", exact=True).fill(laycan)
            hire = forward_page.get_by_label("Handysize (USD/hari)", exact=True)
            expect(hire).to_be_disabled()
            expect(hire).to_have_value("18.250")
            expect(calculate_forward).to_be_enabled()
            with forward_page.expect_response("**/api/v1/evaluate") as calculated:
                calculate_forward.click()
            evaluation = calculated.value.json()
            nominal = evaluation["result"]["classes"]["Handysize"]["nominal"]["minimum_offer_usd_mt"]
            selected = evaluation["forward"]["points"][1]["range"]
            formatter = "{:,.2f}".format
            freight_range = "–".join(formatter(Decimal(selected[side]["freight_usd_mt"])).replace(".", ",")
                                     for side in ("low", "high"))
            expect(freight_curve.locator("tr[aria-current=true]")).to_contain_text(freight_range)
            expect(hire_curve.locator("tr[aria-current=true]")).to_contain_text(hire_range)
            with forward_page.expect_response("**/api/v1/cases/refresh-market") as refreshed:
                forward_page.reload()
            assert refreshed.value.ok
            forward = refreshed.value.json()["forward"]["Handysize"]
            assert forward["selected"]["usd_day"] == "18250"
            assert forward["points"][1]["freight_usd_mt"] == nominal
            expect(freight_curve.locator("tr[aria-current=true]")).to_be_visible()
            expect(hire_curve.locator("tr[aria-current=true]")).to_be_visible()
            assert not errors, errors
            browser.close()
        print("PASS: React + FastAPI case import/export, FreightX, FFA curve, brief, matrix and responsive layout.")
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    main()
