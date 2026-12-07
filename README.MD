# PILOG Freight Desk

Kalkulator biaya voyage dan tarif freight per ton untuk dry bulk dan amonia. Semua voyage dihitung satu arah dari pelabuhan muat ke pelabuhan bongkar. Hasilnya mencakup Commercial Brief, pembanding pasar, dan Spread Matrix.

Kasus baru memakai kebijakan kapasitas `CAP.2` dengan formula voyage FD.4 atau FD.5. Sistem memeriksa batas volume, berat dan draft setiap pelabuhan, lalu membagi biaya voyage dengan muatan yang ditagihkan. Batas yang masih bergantung pada asumsi diberi label estimasi. Untuk amonia, densitas awal 0,6814 MT/m³ dan fraksi tangki 98% adalah basis perencanaan. Total utilisasi ditampilkan jika volume heel bisa dihitung. Paket lama mengikuti kebijakan kapasitas yang tersimpan.

## Stack dan library

- **Frontend** memakai React, TypeScript, Vite, Tailwind CSS, dan Radix UI.
- **Backend** memakai Python, FastAPI, Uvicorn, Searoute, Requests, dan pypdfium2.

![Commercial Brief untuk pengiriman urea dari Bontang ke Mundra](.github/assets/freight-desk.png)
