# PILOG Freight Desk

Kalkulator freight dry bulk dan amonia dengan Spread Matrix dan Commercial Brief. Dibangun dengan React dan FastAPI.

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

**Dry bulk** memilih Handysize, Supramax Tess58, atau Ultramax untuk satu arah. **Amonia FD.5** memakai densitas perencanaan **0,6814 MT/m³** dan memilih SR atau Handy SR. Pemilihan otomatis memprioritaskan kelas terkecil yang memuat batas atas toleransi. Freight dihitung per skenario untuk kelas yang lulus pemeriksaan tersebut. Fraksi 98% merupakan asumsi awal untuk volume tangki geometris. Gunakan kapasitas serta kompatibilitas yang telah dikonfirmasi pemilik kapal dan terminal untuk keperluan operasional.

Kasus amonia baru memakai contoh 3.000 MT jika muatan awal belum diedit. Profil SR memakai Epsilongas dan profil Handy SR memakai MT Nashwan sesuai Form C. Tarif sewa awal adalah perkiraan kelas LPG Fearnpulse dalam USD/bulan dibagi 30, dibulatkan ke USD/hari. Tarif, spesifikasi, dan angka operasi tetap bisa disesuaikan. Draft, batas muatan pada draft, dan harga jual bisa dikosongkan. [Fearnpulse LPG](https://fearnpulse.com/#3)

Kasus amonia baru memakai preset Operasi Pelabuhan yang sama dengan dry bulk, termasuk laju transfer dalam MT/hari, biaya pelabuhan, SHINC, dan margin waktu. Ubah angka sesuai data terminal, lalu isi tarif sewa harian serta spesifikasi dan konsumsi kapal yang masih kosong. Batas draft pelabuhan diisi dalam meter. Untuk amonia, masukkan juga batas muatan dalam MT dari data kapal atau terminal bila tersedia. Kasus baru memakai round voyage dengan jarak ballast mengikuti jarak laden dan tonase skenario sebagai dasar tagihan. Pemeriksaan yang belum terverifikasi tetap terlihat di Commercial Brief. Spread Matrix meminta data terminal pengganti saat rute berubah.

Kasus amonia FD.4 menyimpan basis 0,684 MT/m³ dan return leg simetris. Tombol **Salin ke model amonia baru** membuat kasus FD.5 terpisah dengan preset operasi pelabuhan. Periksa kembali preset, tarif, dan spesifikasi kapal sesuai kasus. Contoh numerik pengujian tersedia di `tests/fixtures/ammonia_fd5_golden.json`. [Spesifikasi amonia](docs/AMMONIA_FREIGHT_ENGINE_HANDOVER.md)

Pilihan pelabuhan dan koordinat ada di `data/catalogs/ports.json`. Jarak laut diestimasi dengan Searoute.

Setiap perhitungan yang selesai masuk ke **Riwayat kasus** di browser. Buka hasil lama dari riwayat atau download paket JSON untuk dipindah ke browser lain.

## Harga pasar menurut rute

Saat pelabuhan muat atau bongkar berubah, Freight Desk mengambil harga bunker Ship & Bunker dan memilih seri sewa dari laporan FreightX terbaru yang tersedia di aplikasi. Harga bunker mengikuti pasar pelabuhan muat. Jika pelabuhan muat belum terpetakan, sistem memakai pasar pelabuhan bongkar. Quotation yang diisi manual tetap berlaku untuk kolom tersebut.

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

Benchmark bunker mewakili harga indikatif USD/MT. Untuk pengisian di pelabuhan tertentu, gunakan quotation pemasok. Jika pembaruan gagal, sistem hanya boleh memakai harga terakhir dari hub yang sama dan menampilkan tanggalnya. Katalog menyertakan snapshot cadangan Singapore. Jika hub lain belum memiliki harga tersimpan, pengguna mengisi harga secara manual.

Saat halaman dimuat ulang atau **Kasus baru** dibuka, sistem memeriksa tabel spot Baltic di FreightX dan menyimpan laporan valid terbaru. Jika sumber gagal diakses, sistem memakai snapshot valid terakhir dan tetap menampilkan tanggal laporan.

Untuk sewa dry bulk otomatis, sistem memilih pembanding rute Baltic per kelas, lalu rata-rata kelas jika pembanding rute belum cocok. Bontang–Paradip, misalnya, menggunakan `S8_63` untuk Ultramax. Supramax Tess58 bisa memakai seri 63.500 DWT sebagai estimasi saat basis 58 ribu DWT belum tersedia. Quotation manual tetap berlaku. [Panduan benchmark Baltic Exchange](https://www.balticexchange.com/content/dam/balticexchange/consumer/documents/data-services/documentation/ocean-bulk-guides-policies/GMB.pdf)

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
