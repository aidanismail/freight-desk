# Freight Desk

Kalkulator biaya voyage dan tarif freight per ton untuk dry bulk dan amonia. Semua voyage dihitung satu arah dari pelabuhan muat ke pelabuhan bongkar. Hasilnya mencakup Commercial Brief, pembanding pasar, dan Spread Matrix.

Kasus baru memakai kebijakan kapasitas `CAP.2` dengan formula voyage FD.4 atau FD.5. Sistem memeriksa batas volume, berat dan draft setiap pelabuhan, lalu membagi biaya voyage dengan muatan yang ditagihkan. Batas yang masih bergantung pada asumsi diberi label estimasi. Untuk amonia, densitas awal 0,6814 MT/m³ dan fraksi tangki 98% adalah basis perencanaan. Total utilisasi ditampilkan jika volume heel bisa dihitung. Paket lama mengikuti kebijakan kapasitas yang tersimpan.

## Jalankan di Windows

Siapkan Python 3.12 dan Node.js 22 dengan npm. Jalankan dari folder repo.

```powershell
.\start.cmd
```

Script membuat `.venv` jika diperlukan, memasang dependensi Python dan Node.js, lalu menjalankan frontend dan API. Buka [http://127.0.0.1:5173](http://127.0.0.1:5173). Tekan `Ctrl+C` di terminal untuk berhenti.

## Stack dan library

- **Frontend** memakai React, TypeScript, Vite, Tailwind CSS, dan Radix UI.
- **Backend** memakai Python, FastAPI, Uvicorn, Searoute, Requests, dan pypdfium2.

![Commercial Brief untuk pengiriman urea dari Bontang ke Mundra](.github/assets/freight-desk.png)
