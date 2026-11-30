"""Exercise the compiled React app and FastAPI together in a local browser."""
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[2]


def main():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    # Smoke tests use the seeded market cache, independent of today's network availability.
    code = """
import sys
from unittest.mock import patch
import uvicorn
sys.path.insert(0, 'src')
from pilog_cfr_dss.api.main import create_app
from pilog_cfr_dss.sources.shipandbunker import market_url
def bunker(market):
    prices = {
        "Singapore": {"VLSFO": "831.50", "LSMGO": "1090.00"},
        "Houston": {"VLSFO": "734.50", "LSMGO": "1159.50"},
    }
    return {"provider": "Ship & Bunker", "url": market_url(market), "observed_on": "2026-11-27",
            "fetched_at": "2026-11-27T09:00:00+00:00", "prices": prices[market]}
with patch('pilog_cfr_dss.api.main.fetch_snapshot', side_effect=OSError), patch('pilog_cfr_dss.api.main.verify_benchmarks', side_effect=OSError), patch('pilog_cfr_dss.api.main.fetch_prices', side_effect=bunker), patch('pilog_cfr_dss.api.main.read_prices', return_value=None), patch('pilog_cfr_dss.api.main.save_prices'):
    uvicorn.run(create_app(risk_enabled=False), host='127.0.0.1', port=int(sys.argv[1]))
"""
    server = subprocess.Popen([sys.executable, "-B", "-c", code, str(port)], cwd=ROOT)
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
            browser = pw.chromium.launch(channel="msedge", headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 960})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base_url)
            calculate = page.get_by_role("button", name="Hitung Freight", exact=True)
            expect(calculate).to_be_enabled(timeout=30000)
            history = page.get_by_role("complementary", name="Riwayat kasus")
            expect(history.get_by_text("Hasil perhitungan freight akan muncul di sini.")).to_be_visible()
            expect(page.get_by_text("FIS · HS7TC", exact=False)).to_be_visible()
            expect(page.get_by_label("Muatan nominal (MT)", exact=True)).to_have_value("30.000")
            expect(page.get_by_label("Harga VLSFO (USD/MT)", exact=True)).to_have_value("831,5")
            expect(page.get_by_label("Harga LSMGO (USD/MT)", exact=True)).to_have_value("1.090,0")
            distance = page.get_by_label("Jarak laut (NM)", exact=True)
            distance.focus()
            distance.fill("4015.8396")
            distance.press("Tab")
            expect(distance).to_have_value("4.015")
            with page.expect_request("**/api/v1/evaluate") as calculation:
                calculate.click()
            assert calculation.value.post_data_json["edits"]["distance_nm"] == "4015.8396"
            expect(page.get_by_role("heading", name="Hasil freight", exact=True)).to_be_visible()
            expect(page.get_by_role("heading", name="Handysize", exact=True).first).to_be_visible()
            expect(page.get_by_role("heading", name="Supramax", exact=True).first).to_be_visible()
            expect(history.get_by_role("button", name="Buka kasus Bontang → Mundra")).to_be_visible()
            page.get_by_role("button", name="Pelabuhan bongkar", exact=True).click()
            page.get_by_placeholder("Cari pelabuhan atau negara").fill("Hai Phong")
            page.get_by_role("option", name="Hai Phong, Vietnam").click()
            expect(page.get_by_text("FIS · Handysize Pacific 3TC", exact=False)).to_be_visible()
            page.get_by_role("combobox", name="Hitung waktu berdasarkan").first.press("Space")
            page.get_by_role("option", name="Kalender operasi").press("Enter")
            page.get_by_text("Jam kerja mingguan", exact=True).click()
            page.get_by_role("checkbox", name="Atur jam kerja per hari").check()
            page.get_by_role("button", name="Tambah interval Senin", exact=True).click()
            page.get_by_role("button", name="Hapus interval Senin 2", exact=True).click()
            expect(page.get_by_role("button", name="Hapus interval Senin 2", exact=True)).to_have_count(0)
            page.get_by_text("Biaya tambahan", exact=True).click()
            page.get_by_role("button", name="Tambah biaya", exact=True).click()
            remove_cost = page.get_by_role("button", name="Hapus biaya Biaya lain", exact=True)
            expect(remove_cost).to_be_visible()
            assert remove_cost.bounding_box()["width"] <= 36
            remove_cost.click()
            expect(remove_cost).to_have_count(0)
            file = ROOT / "tests/fixtures/fd3_risk_pilog_open_hire.json"
            with page.expect_response("**/api/v1/cases/import"):
                page.locator('input[type="file"]').set_input_files(str(file))
            expect(page.get_by_role("button", name="Pelabuhan bongkar", exact=True)).to_contain_text("Hai Phong")
            expect(page.get_by_role("checkbox", name="Analisis risiko dan mitigasi")).to_have_count(0)
            calculate.click()
            expect(page.get_by_role("heading", name="Commercial Brief", exact=True)).to_be_visible()
            with page.expect_download() as dl:
                page.get_by_role("button", name="Download brief", exact=True).click()
            brief = dl.value.path().read_text(encoding="utf-8")
            assert brief.count("\n## ") == 5
            assert "Kajian beli FFA" not in brief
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
            with page.expect_response("**/api/v1/cases/default") as refreshed:
                page.reload()
            assert refreshed.value.headers["cache-control"] == "no-store"
            expect(calculate).to_be_enabled(timeout=30000)
            expect(history.get_by_role("listitem")).to_have_count(2)
            page.get_by_role("button", name="Pelabuhan muat", exact=True).click()
            page.get_by_placeholder("Cari pelabuhan atau negara").fill("Barranquilla")
            page.get_by_role("option", name="Barranquilla, Colombia").click()
            expect(page.get_by_role("link", name="Ship & Bunker Houston")).to_be_visible(timeout=15000)
            expect(page.get_by_label("Harga VLSFO (USD/MT)", exact=True)).to_have_value("734,5")
            expect(page.get_by_text("FIS · HS7TC", exact=False)).to_be_visible()
            page.get_by_role("button", name="Pelabuhan bongkar", exact=True).click()
            page.get_by_placeholder("Cari pelabuhan atau negara").fill("Jorf Lasfar")
            page.get_by_role("option", name="Jorf Lasfar, Morocco").click()
            expect(page.get_by_text("FIS · Handysize Atlantic 4TC", exact=False)).to_be_visible(timeout=15000)
            expect(page.get_by_label("Handysize (USD/hari)", exact=True)).to_have_value("18.430")
            page.route("**/api/v1/evaluate", lambda route: route.abort())
            history.get_by_role("button", name="Buka kasus Bontang → Hai Phong").click()
            expect(page.get_by_role("button", name="Download brief", exact=True)).to_be_visible()
            expect(page.get_by_text("Kajian beli FFA.", exact=True)).to_have_count(0)
            page.set_viewport_size({"width": 390, "height": 844})
            history.get_by_role("button", name="Riwayat kasus").click()
            page.route("**/api/v1/cases/export", lambda route: route.abort())
            with page.expect_download() as saved:
                history.get_by_role("button", name="Download kasus Bontang → Mundra").click()
            page.locator('input[type="file"]').set_input_files(str(saved.value.path()))
            expect(page.get_by_role("button", name="Pelabuhan bongkar", exact=True)).to_contain_text("Mundra, India")
            expect(page.get_by_label("Jarak laut (NM)", exact=True)).to_have_value("4.015")
            page.once("dialog", lambda dialog: dialog.accept())
            history.get_by_role("button", name="Hapus riwayat Bontang → Hai Phong").click()
            expect(history.get_by_role("listitem")).to_have_count(1)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors, errors
            browser.close()
        print("PASS: React + FastAPI with risk hidden, case import/export, FIS, brief, matrix and responsive layout.")
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    main()
