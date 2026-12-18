# Freight Desk

Kalkulator biaya voyage dan tarif freight per ton untuk dry bulk, amonia, dan estimasi awal breakbulk. Semua voyage dihitung satu arah dari pelabuhan muat ke pelabuhan bongkar. Hasilnya mencakup Commercial Brief, pembanding pasar, dan Spread Matrix.

Kasus baru memakai kebijakan kapasitas `CAP.2` dengan formula voyage FD.4 atau FD.5. Sistem memeriksa batas volume, berat dan draft setiap pelabuhan, lalu membagi biaya voyage dengan muatan yang ditagihkan. Batas yang masih bergantung pada asumsi diberi label estimasi. Untuk amonia, densitas awal 0,6814 MT/m³ dan fraksi tangki 98% adalah basis perencanaan. Total utilisasi ditampilkan jika volume heel bisa dihitung. Paket lama mengikuti kebijakan kapasitas yang tersimpan.

## Jalankan di Windows

Siapkan Python 3.12 dan Node.js 22 dengan npm. Jalankan dari folder repo.

```powershell
.\start.cmd
```

Script membuat `.venv` jika diperlukan, memasang dependensi Python dan Node.js, lalu menjalankan frontend dan API. Setelah Supabase disiapkan, script otomatis memakai konfigurasi lokal yang tersimpan. Buka [Freight Desk](http://127.0.0.1:5173) atau langsung ke [Katalog](http://127.0.0.1:5173/katalog). Tekan `Ctrl+C` di terminal untuk berhenti.

### Katalog internal PostgreSQL

#### Supabase Cloud

Buat proyek pengembangan di [Supabase](https://supabase.com/dashboard/new), simpan password database, lalu buka **Connect → Session pooler** dan salin URI untuk port 5432. Dari **Database Settings**, unduh sertifikat root PostgreSQL. Jalankan setup dari root repositori dengan path sertifikat yang diunduh.

```powershell
.\.venv\Scripts\python.exe scripts/catalog_admin.py setup-supabase --ca "<path sertifikat Supabase>"
```

Masukkan URI dan password ketika diminta di terminal. Setup membuat schema katalog, memuat data awal, dan membuat role khusus baca untuk aplikasi. Koneksi memverifikasi sertifikat Supabase. Konfigurasi disimpan di `runtime/catalog-supabase.json`, yang diabaikan Git. Jalankan ulang perintah yang sama untuk melanjutkan bila setup terputus.

```powershell
.\start.cmd
```

Buka [Katalog](http://127.0.0.1:5173/katalog) dan masukkan password. Untuk memilih password pengembangan, isi `FREIGHT_DESK_CATALOG_PASSWORD` di `.env` pada root repo. Nilai dari `.env` berlaku jika tersedia. Restart aplikasi setelah mengubahnya. Git mengabaikan file itu. Saat menjalankan impor, baca `writer_url` dari `runtime/catalog-supabase.json` ke `FREIGHT_DESK_CATALOG_WRITER_URL` di terminal khusus impor.

#### PostgreSQL lokal dengan Docker

Untuk menjalankan katalog internal, siapkan PostgreSQL 17 atau gunakan kontainer Docker lokal berikut. Jalankan dari root repositori dalam satu sesi PowerShell. Gunakan langkah pembuatan kontainer sekali.

```powershell
if (-not (Test-Path .\.venv\Scripts\python.exe)) { py -3.12 -m venv .venv }
$freightPython = '.\.venv\Scripts\python.exe'
& $freightPython -m pip install -r requirements.txt

$env:POSTGRES_PASSWORD = & $freightPython -c "from secrets import token_hex; print(token_hex(24))"
docker run -d --name freight-desk-postgres -p 127.0.0.1:5432:5432 -e POSTGRES_PASSWORD -e POSTGRES_DB=freight_desk -v freight-desk-postgres:/var/lib/postgresql/data postgres:17-alpine
$env:FREIGHT_DESK_DATABASE_URL = "postgresql://postgres:${env:POSTGRES_PASSWORD}@127.0.0.1:5432/freight_desk"
$env:FREIGHT_DESK_CATALOG_PASSWORD = & $freightPython scripts/catalog_admin.py password
docker exec freight-desk-postgres pg_isready -h 127.0.0.1 -U postgres -d freight_desk
```

Setelah `pg_isready` menampilkan `accepting connections`, jalankan blok berikut di terminal yang sama. Jika Freight Desk sedang berjalan, hentikan dulu launcher lama dengan `Ctrl+C` di terminalnya.

```powershell
& $freightPython scripts/catalog_admin.py init
.\start.cmd
```

Buka [Katalog](http://127.0.0.1:5173/katalog) dan masukkan password katalog yang kamu set di `.env` atau environment. Simpan password PostgreSQL dan password katalog di pengelola kredensial. Pada sesi berikutnya, set ulang variabel Freight Desk yang diperlukan, jalankan `docker start freight-desk-postgres` bila perlu, lalu jalankan `.\start.cmd`. Gunakan port host lain jika 5432 sudah dipakai dan samakan port pada URL database. Untuk menghentikan database lokal, jalankan `docker stop freight-desk-postgres`.

Bila memakai PostgreSQL yang sudah tersedia, isi `FREIGHT_DESK_DATABASE_URL` dengan URL database tersebut. URL environment ini memiliki prioritas atas konfigurasi Supabase yang tersimpan. Untuk lingkungan bersama, berikan role API akses `USAGE` pada schema `freight_catalog` dan `SELECT` pada tabelnya. Jalankan `init` dan `import` dengan role pemilik schema melalui `FREIGHT_DESK_CATALOG_WRITER_URL`. Jika keduanya belum tersedia, kalkulator memakai data berkas.

Kalkulator dan dropdown terbuka untuk pengguna demo. Tetapkan `FREIGHT_DESK_CATALOG_PASSWORD` di environment backend untuk membuka `/katalog` dan detailnya melalui formulir password. Sesi katalog berlaku delapan jam di proses backend yang menerbitkannya. Setelah backend dimulai ulang, buka katalog dengan password lagi. Akses jarak jauh memakai HTTPS.

`init` membuat schema dan memuat pelabuhan, komoditas, serta profil perhitungan yang sudah ada. Profil kelas kapal tampil di kalkulator. Isi katalog kapal bernama dan breakbulk berasal dari data yang sudah ditinjau. FFA dan bunker tetap memakai alur pembaruan pasar yang ada.

#### Impor data yang sudah ditinjau

Sediakan berkas JSON lokal dengan `dataset` berupa `ports`, `commodities` atau `vessels`. Setiap berkas membawa `source.provider`, `source.reference`, dan salah satu dari `source.observed_on` (YYYY-MM-DD) atau `source.edition`. Gunakan `code` yang stabil untuk setiap rekaman. Contoh format breakbulk berikut memakai data ilustrasi.

```json
{
  "dataset": "commodities",
  "source": {
    "provider": "Internal review",
    "reference": "Synthetic import example",
    "observed_on": "2026-12-17"
  },
  "records": [
    {"code": "example-bagged", "name": "Example bagged cargo", "kind": "breakbulk", "packaging": "Bag", "piece_weight_mt": "0.05"}
  ]
}
```

```powershell
.\.venv\Scripts\python.exe scripts/catalog_admin.py import C:\private\reviewed-catalog.json
.\.venv\Scripts\python.exe scripts/catalog_admin.py import C:\private\reviewed-catalog.json --publish
```

Muat ulang Freight Desk setelah publikasi untuk melihat pembaruan katalog.

- **Pelabuhan** memerlukan `country`. Gunakan `locode`, `djpl_code`, `longitude`, `latitude`, `channel_draft_m`, atau `terminals` bila tersedia. Setiap terminal dan dermaga memiliki `code` dan `name`. Isi `berths[].max_draft_m` pada terminal sumbernya. Set `enable_routing` ke `true` setelah koordinat ditinjau. SeaRoute mengisi estimasi jarak dan kasus menyimpan sumber koordinat. ID katalog tetap dipakai bila UN/LOCODE belum diketahui. Pengguna dapat mengedit jarak dan asumsi operasi pelabuhan.
- **Komoditas** memakai `kind` berupa `dry_bulk`, `liquid_bulk` untuk kode `ammonia`, atau `breakbulk`. Untuk dry bulk, batas atas `sf_max_m3_mt` menjadi default saat rentang IMSBC tersedia. Nilai perencanaan 1,315 m³/MT dipakai bila faktor belum tersedia. Breakbulk memakai estimasi dry bulk dengan stowage factor yang dimasukkan pengguna. Nilai dan sumber yang dipakai disimpan di paket kasus.
- **Kapal** memerlukan `kind` dan setidaknya satu IMO, MMSI, atau pasangan `registration_authority` serta `registration_number`. Impor registri menerima `Handysize`, `Supramax`, `SR`, dan `Handy SR`. Untuk `Tug` atau `Barge`, gunakan `"vessel_origin": "local_curated"` pada tingkat berkas dan registrasi `DJPL` pada rekaman kapal.

### Render staging

Service `freight-desk-staging` memakai branch `dev`. Build dan start command tersedia di `render.yaml`. Setelah Supabase diinisialisasi dan data disetujui untuk staging sudah diimpor, atur **Environment** pada service tersebut:

1. Tambahkan **Secret File** bernama `supabase-ca.crt`, lalu masukkan isi sertifikat root Supabase yang telah diunduh.
2. Salin koneksi khusus baca dengan perintah berikut di root repo Windows. Paste nilai clipboard ke environment variable `FREIGHT_DESK_DATABASE_URL`.

   ```powershell
   .\.venv\Scripts\python.exe scripts/catalog_admin.py render-url | Set-Clipboard
   ```

3. Buat password kuat khusus staging dan paste ke `FREIGHT_DESK_CATALOG_PASSWORD`.

   ```powershell
   .\.venv\Scripts\python.exe scripts/catalog_admin.py password | Set-Clipboard
   ```

4. Simpan pengaturan sesuai jadwal rilis staging. Koneksi database menggunakan `sslmode=verify-full` dan `/etc/secrets/supabase-ca.crt`. Setelah rilis branch `dev`, buka `/api/v1/readiness` untuk memeriksa koneksi dan seed katalog; respons yang diharapkan adalah `{"status":"ok","catalog":"postgresql"}`. Buka kalkulator dan `/katalog` untuk memverifikasi akses masing-masing.

Render tetap memakai akun database read-only. File `.env`, konfigurasi `runtime`, dan PDF sumber tetap pada lingkungan lokal. Rujukan: [Render secrets](https://render.com/docs/configure-environment-variables) dan [Supabase PostgreSQL connection](https://supabase.com/docs/guides/database/connecting-to-postgres).

## Stack dan library

- **Frontend** memakai React, TypeScript, Vite, Tailwind CSS, dan Radix UI.
- **Backend** memakai Python, FastAPI, Uvicorn, Searoute, Requests, pypdfium2, dan Psycopg untuk PostgreSQL.

![Commercial Brief untuk pengiriman urea dari Bontang ke Mundra](.github/assets/freight-desk.png)
