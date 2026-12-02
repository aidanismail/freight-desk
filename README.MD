# PILOG Freight Desk

Kalkulator freight dry bulk untuk Handysize dan Supramax, dengan Spread Matrix, analisis risiko, dan Commercial Brief. Dibangun dengan React dan FastAPI.

## Jalankan di Windows

Dari root repo, gunakan Python 3.12 dan Node.js 22.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd --prefix frontend ci
.\.venv\Scripts\python.exe scripts/dev.py
```

Buka [http://127.0.0.1:5173](http://127.0.0.1:5173). Perubahan frontend dan backend terdeteksi saat file disimpan. Tekan `Ctrl+C` untuk berhenti.

## Preview build

```powershell
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn pilog_cfr_dss.api.main:app --app-dir src --host 127.0.0.1 --port 8000
```

Buka [http://127.0.0.1:8000](http://127.0.0.1:8000).

## Coba kasus

Buka paket contoh `tests/fixtures/fd3_bontang_hai_phong.json`, lalu klik **Hitung Freight**.

Untuk belajar modul risiko dan hedging secara lokal, jalankan `$env:FREIGHT_RISK_ENABLED = '1'` di PowerShell sebelum memulai server. Mode demo menyembunyikan modul ini secara default.

Setiap perhitungan yang selesai masuk ke **Riwayat kasus** di browser. Buka hasil lama dari riwayat atau download paket JSON untuk dipindah ke browser lain.

## Harga pasar menurut rute

Saat pelabuhan muat atau bongkar berubah, Freight Desk mengambil harga bunker Ship & Bunker dan memilih seri sewa dari laporan FIS terbaru yang tersedia di aplikasi. Harga bunker mengikuti pasar pelabuhan muat. Jika pelabuhan muat belum terpetakan, sistem memakai pasar pelabuhan bongkar. Quotation yang diisi manual tetap berlaku untuk kolom tersebut.

| Pasar pelabuhan dalam katalog | Pembanding bunker |
|---|---|
| Asia Tenggara, Bangladesh dan Australia | [Singapore](https://shipandbunker.com/prices/apac/sea/sg-sin-singapore) |
| China, Jepang, Korea Selatan dan Taiwan | [Hong Kong](https://shipandbunker.com/prices/apac/ea/cn-hok-hong-kong) |
| Teluk AS dan Karibia, termasuk Barranquilla, Jose dan Point Lisas | [Houston](https://shipandbunker.com/prices/am/usgac/us-hou-houston) |
| Pantai Pasifik Meksiko dan Chile | [LA / Long Beach](https://shipandbunker.com/prices/am/nampac/us-lax-la-long-beach) |
| Pesisir Atlantik Brasil, Argentina dan Uruguay | [Santos](https://shipandbunker.com/prices/am/samatl/br-ssz-santos) |
| Antwerp | [Antwerp](https://shipandbunker.com/prices/emea/nwe/be-anr-antwerp) |
| Eropa Utara dan Barat, termasuk pelabuhan Laut Baltik | [Rotterdam](https://shipandbunker.com/prices/emea/nwe/nl-rtm-rotterdam) |
| Maroko, Portugal, Aljazair dan Nigeria | [Gibraltar](https://shipandbunker.com/prices/emea/medabs/gi-gib-gibraltar) |
| Libya, Mesir dan Italia | [Piraeus](https://shipandbunker.com/prices/emea/medabs/gr-pir-piraeus) |
| Turki dan pelabuhan Laut Hitam | [Istanbul](https://shipandbunker.com/prices/emea/medabs/tr-ist-istanbul) |
| Timur Tengah, India dan Richards Bay di sisi Samudra Hindia | [Fujairah](https://shipandbunker.com/prices/emea/me/ae-fjr-fujairah) |

Benchmark bunker mewakili harga indikatif USD/MT. Untuk pengisian di pelabuhan tertentu, gunakan quotation pemasok. Jika pembaruan gagal, sistem hanya boleh memakai harga terakhir dari hub yang sama dan menampilkan tanggalnya. Jika hub tersebut belum memiliki harga tersimpan, kolom harga tetap kosong.

Saat halaman dimuat ulang atau **Kasus baru** dibuka, sistem memeriksa laporan PDF yang dipublikasikan FIS dan menyimpan laporan valid terbaru. Jika sumber gagal diakses, sistem memakai snapshot valid terakhir dan tetap menampilkan tanggal laporan.

Untuk hire otomatis, sistem mencocokkan arah PoL–PoD dengan pembanding rute Baltic per kelas. Bontang–Zhanjiang, misalnya, memakai `S10` untuk Supramax. PoL dan PoD mewakili rute muatan. Delivery dan redelivery kapal mengikuti fixture aktual. Jika pembanding rute belum cocok, ambigu, atau tarifnya tidak tersedia, sistem memakai basket yang sesuai atau rata-rata kelas `HS7TC` / `S11TC`. Sistem mengevaluasi ulang pilihan saat pelabuhan berubah dan mempertahankan quotation manual. [Panduan benchmark Baltic Exchange](https://www.balticexchange.com/content/dam/balticexchange/consumer/documents/data-services/documentation/ocean-bulk-guides-policies/GMB.pdf)

## Pengujian

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-ui-test.txt
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -t .
.\.venv\Scripts\python.exe -B tests/ui/react_smoke.py
```

Di Windows, tes browser memakai Microsoft Edge dan build React dari bagian **Preview build**. Di Linux dan macOS, instal Chromium dengan `python -m playwright install chromium` sebelum menjalankan tes.

## CI dan deploy

GitHub Actions menjalankan build React, suite Python, dan tes browser pada push ke `main`, `dev`, dan `feature/ffa-hedging`, serta pada PR ke `main` atau `dev`.

Layanan demo Render mengikuti branch `main`. Di pengaturan layanan Render, pilih **Auto-Deploy → After CI Checks Pass** agar deploy menunggu hasil GitHub Actions. Gunakan `/api/v1/health` sebagai health check. [Dokumentasi Render](https://render.com/docs/deploys#integrating-with-ci)
