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
| Visualisasi 3D | CesiumJS (web dashboard) |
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
- **Web** (`web/`) — dashboard CesiumJS.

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
cd web && python3 -m http.server 3000                   # dashboard
```

Perekaman trace + replay + perbandingan algoritma: lihat dokumentasi internal.

## Struktur repo (ringkas)

```
find_satellites.py   controller.py   api.py   topo.py   run_controller.sh
topology.py  handover.py  replay_harness.py        # infra record/replay (sumber tunggal)
compare_runs.py  compare_visualizer.py  find_tick.py  # tooling perbandingan
analyze_order_sensitivity.py  healthcheck_run.py      # diagnosis environment
tests/     # golden, determinism, test_runner, visualizer, fixtures
web/       # dashboard CesiumJS (7 modul JS, bukan ES modules)
traces/    # rekaman ephemeris (.jsonl + .manifest.json)
```

## Testing (tanpa sudo, cepat)

```bash
./env/bin/python3 tests/test_golden.py         # topology/handover == referensi beku
./env/bin/python3 tests/test_determinism.py    # harness deterministik
```

## Status

Penelitian aktif. Environment tervalidasi sebagai *controlled variable* untuk
geometri (replay byte-identik); perbandingan performa algoritma ISL di emulator
menunggu penyelesaian wiring topologi. Detail roadmap ada di dokumentasi internal.
