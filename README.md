# Starlink LEO SDN Emulation — Mininet + Ryu

Emulasi jaringan satelit LEO Starlink berbasis **SDN** untuk mengukur performa
**TCP/UDP** (throughput, latency, packet loss, CWND) selama event **handover**
satelit. Posisi satelit **nyata** dari TLE CelesTrak (via Skyfield/SGP4), diamati
dari **Bulukumba** & **Pare-Pare**, Sulawesi Selatan, Indonesia.

Fokus riset: **perbandingan algoritma routing/ISL** pada geometri konstelasi yang
identik (via mode record/replay trace-driven — *controlled variable*), dengan
konstruksi topologi ISL sebagai kontribusi metodologis (environment engineering &
validation).

## Stack

| Lapisan | Teknologi |
|---|---|
| Topologi | Mininet (15 satelit OVS + 3 antena + 3 host) |
| Controller SDN | Ryu, OpenFlow 1.3 |
| REST API | FastAPI (port 8080) |
| Visualisasi 3D | CesiumJS 1.148 + Vite (`frontend/`) |
| Astrodinamika | Skyfield / SGP4 |

## Arsitektur (4 komponen)

```
CelesTrak TLE → find_satellites.py → mesh_ephemeris_dynamic.json
                                          ↓                ↓
                              controller.py (routing)   api.py :8080
                                          ↓                ↓
                              controller_state.json → web (CesiumJS :3000)
```

- **Radar** (`find_satellites.py`) — hitung posisi/elevasi/jarak satelit tiap
  detik; mode `--live` / `--record` / `--replay`.
- **Controller** (`controller.py`) — routing (ingress elevasi + egress terdekat +
  shortest-path ISL), handover make-before-break, TC netem (delay/bw/loss),
  anti-bocor fisik-vs-logis.
- **API** (`api.py`) — `/api/satellites` & `/api/state`.
- **Web** (`frontend/`) — dashboard CesiumJS. Versi lama tanpa build masih ada di
  `web/` sampai versi baru dinyatakan setara.

## Menjalankan (ringkas)

Dua virtualenv terpisah: `env/` (proyek) & `~/Downloads/ryu-env-39/` (Ryu, Python 3.9).

```bash
# Pulihkan env proyek bila perlu:
python3 -m venv env && source env/bin/activate && pip install -r requirements.txt

# 4 terminal:
sudo ./env/bin/python3 find_satellites.py --live       # radar
uvicorn api:app --host 127.0.0.1 --port 8080            # API
sudo python3 topo.py                                    # topologi Mininet
source ~/Downloads/ryu-env-39/bin/activate && sudo bash run_controller.sh   # controller
cd frontend && npm ci && npm run dev                    # dashboard, http://127.0.0.1:3000
```

### Dashboard (`frontend/`)

Butuh Node 22.12 atau lebih baru. `npm ci` cukup sekali, atau saat versi paket berubah.

```bash
npm run dev                     # untuk pemakaian sehari-hari dan pengembangan
npm run build && npm run preview  # versi build, juga di port 3000
npm test                        # uji unit
npm run mock                    # API tiruan di :8080, tanpa Mininet dan radar
npm run mock -- --dish 2 --sats 15 --legacy
```

- API lain: buka `http://127.0.0.1:3000/?api=http://host:port`.
- Memakai `/api/snapshot` bila ada; bila 404, memakai `/api/satellites` dan `/api/state`.
- Peta bawaan "Citra satelit" disajikan lokal dan tetap tampil tanpa internet.
  "Peta jalan" (OpenStreetMap) butuh internet.
- **Matikan "Gerak Halus" saat mengukur RTT di komputer yang sama.** Saat menyala,
  peta dirender sekitar 20 kali per detik dan memakai GPU/CPU. Saat mati, peta
  dirender sekali per tick. Pilihan ini diingat browser.
- Dengan "Gerak Halus", posisi satelit bergeser di antara dua tick radar, jadi
  gambar tertinggal paling lama sekitar satu tick. Panel selalu menampilkan data terbaru.
- Ukuran dan bentuk satelit adalah ilustrasi per versi (`scripts/build-models.mjs`),
  jauh lebih besar dari skala sebenarnya. Pulsa pada rute hanya penanda arah
  terminal ke gateway, bukan laju paket.
- Klik satelit: garis putih adalah wilayah yang melihatnya pada elevasi 25° atau lebih.
- Asal citra di `public/earth/`: NASA Blue Marble dan Black Marble (dunia, dari paket npm
  `three-globe`), dan ESA WorldCover Sentinel-2 2021 (Asia Tenggara, CC BY 4.0, memuat data
  Copernicus Sentinel yang dimodifikasi). Laut pada citra ini memakai Blue Marble.
  Kredit di layar jangan dihapus.
- "Delay ISL" dihitung dari jarak antarsatelit, bukan hasil pengukuran, dan tidak
  termasuk uplink dan downlink.
- Untuk API baru, dish tambahan cukup muncul di `terminals`; kode frontend tidak perlu diubah.

Perekaman trace + replay + perbandingan algoritma: lihat dokumentasi internal.

## Struktur repo (ringkas)

```
find_satellites.py   controller.py   api.py   topo.py   run_controller.sh
topology.py  handover.py  replay_harness.py        # infra record/replay (sumber tunggal)
compare_runs.py  compare_visualizer.py  find_tick.py  # tooling perbandingan
analyze_order_sensitivity.py  healthcheck_run.py      # diagnosis environment
tests/     # golden, determinism, test_runner, visualizer, fixtures
frontend/  # dashboard CesiumJS (Vite, ES modules): model.js data, scene.js peta, panels.js panel
web/       # dashboard lama, akan dihapus setelah frontend/ setara
traces/    # rekaman ephemeris (.jsonl + .manifest.json)
```

## Testing (tanpa sudo, cepat)

```bash
./env/bin/python3 tests/test_golden.py         # topology/handover == referensi beku
./env/bin/python3 tests/test_determinism.py    # harness deterministik
(cd frontend && npm test)                      # model data dashboard
```

## Status

Penelitian aktif. Environment tervalidasi sebagai *controlled variable* untuk
geometri (replay byte-identik); perbandingan performa algoritma ISL di emulator
menunggu penyelesaian wiring topologi. Detail roadmap ada di dokumentasi internal.
