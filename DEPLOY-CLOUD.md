# TITAN server tunggal (WebSocket + panel + /ping)

Satu layanan, satu alamat, satu port — sama bentuknya dengan server original
(`titanchess.space:8769` yang merangkap lisensi, engine, dan ping).

| Bagian | Path |
|---|---|
| WebSocket (AUTH / PING / POSITION -> ARROWS) | `/` |
| Ping region (dipakai tombol PING) | `/ping` |
| Panel lisensi (UI) | `/` di browser |
| API panel | `/api/*` |
| Penyimpanan | SQLite `DB_PATH` (default `/data/nordikre.db`) |

## Deploy (Render — gratis, tanpa kartu)

1. Push/unggah folder ini sebagai repo, atau pakai "Deploy from Dockerfile".
2. Buat **Web Service**, environment: Docker, plan Free.
3. Health check path: `/ping`.
4. Variabel lingkungan:

| Nama | Nilai |
|---|---|
| `PORT` | dibiarkan (Render menyuntik sendiri) |
| `DB_PATH` | `/data/nordikre.db` |
| `NORDIKRE_RECOVERY` | ganti dengan rahasia Nordik sendiri |
| `NORDIKRE_SECRET` | opsional, agar sesi panel tidak ikut reset saat redeploy |
| `MOVETIME_MS` | `300` (naikkan 600-800 untuk rapid) |

5. **Disk**: pasang persistent disk di `/data` supaya key tidak hilang saat redeploy.
   Tanpa disk, key tetap hidup antar-restart tapi hilang kalau service dibangun ulang.
6. Setelah hidup, uji: `https://<nama>.onrender.com/ping` harus membalas `{"pong":true,...}`.

## Setelah itu

URL tunggal itu saya tambal ke dex (dua string: `wss://<nama>.onrender.com` dan
`https://<nama>.onrender.com/ping`), lalu APK cukup satu alamat untuk semuanya —
tanpa Netlify, tanpa tunnel, tanpa HP.

Catatan: port publik selalu 443 lewat platform, jadi di APK tidak perlu menulis port.

---
NordikRE
