from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import json
import os
import time

app = FastAPI(title="Starlink SDN API")

# ── QA2 FIX: Hapus allow_credentials=True ────────────────────────────────────
# MASALAH LAMA:
#   allow_origins=["*"] + allow_credentials=True adalah kombinasi yang
#   dilarang spesifikasi CORS (RFC 6454). Browser akan reject preflight
#   request dengan error:
#     "Cannot use wildcard in Access-Control-Allow-Origin
#      when credentials flag is true."
#
# SOLUSI:
#   Hapus allow_credentials=True. API ini tidak menggunakan cookies
#   atau HTTP authentication, sehingga credentials tidak diperlukan.
#   Wildcard origin tetap dipertahankan untuk kemudahan development.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
# ─────────────────────────────────────────────────────────────────────────────

# ── QA1 FIX: Path absolut berbasis lokasi file ini ───────────────────────────
# MASALAH LAMA:
#   file_path = "mesh_ephemeris_dynamic.json"  ← path relatif
#   Jika uvicorn dijalankan dari direktori lain (misal: ~/ atau /tmp/),
#   os.path.exists() akan mencari file di direktori yang salah dan
#   mengembalikan {"status": "waiting"} atau {"status": "error"} secara
#   diam-diam tanpa exception yang jelas.
#
# SOLUSI:
#   Gunakan os.path.dirname(os.path.abspath(__file__)) sebagai BASE_DIR.
#   Semua path file dibangun relatif terhadap lokasi api.py itu sendiri,
#   bukan terhadap working directory saat uvicorn dijalankan.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

EPHEMERIS_FILE     = os.path.join(BASE_DIR, "mesh_ephemeris_dynamic.json")
CONTROLLER_STATE   = os.path.join(BASE_DIR, "controller_state.json")
# ─────────────────────────────────────────────────────────────────────────────

# ── Konstanta TTL ─────────────────────────────────────────────────────────────
# Controller menulis state setiap ~1 detik (simulation loop).
# Formula TTL = 3× interval penulisan untuk toleransi jitter/load spike.
# 5 detik = window aman sebelum dianggap controller sudah mati.
CONTROLLER_STATE_TTL_SECONDS  = 5

# ── QA3 FIX: TTL untuk ephemeris (find_satellites.py) ───────────────────────
# MASALAH LAMA:
#   /api/satellites tidak punya TTL check sama sekali.
#   Jika find_satellites.py crash, HTML terus menampilkan posisi satelit
#   yang stale sementara /api/state sudah menunjukkan "OFFLINE" —
#   dua panel menampilkan realita yang berbeda secara bersamaan.
#
# SOLUSI:
#   Tambahkan TTL check yang sama dengan /api/state.
#   find_satellites.py menulis JSON setiap 1 detik → TTL = 5 detik.
#   Jika file lebih tua dari 5 detik → kembalikan status "waiting"
#   sehingga HTML tahu bahwa data satelit sudah tidak fresh.
EPHEMERIS_TTL_SECONDS = 5
# ─────────────────────────────────────────────────────────────────────────────


@app.get("/api/satellites")
def get_satellites():
    """
    Mengembalikan data posisi satelit dari find_satellites.py.

    QA1: Path absolut — tidak bergantung pada working directory uvicorn.
    QA3: TTL check — jika file lebih tua dari 5 detik, kembalikan
         status 'waiting' agar HTML tahu data sudah stale.
    """
    # QA1: gunakan EPHEMERIS_FILE (path absolut)
    if not os.path.exists(EPHEMERIS_FILE):
        return {
            "status": "waiting",
            "message": "File JSON belum tersedia. Jalankan find_satellites.py"
        }

    # ── QA3 FIX: TTL check ───────────────────────────────────────────────────
    file_age_seconds = time.time() - os.path.getmtime(EPHEMERIS_FILE)
    if file_age_seconds > EPHEMERIS_TTL_SECONDS:
        return {
            "status": "waiting",
            "message": (
                f"Data satelit tidak diperbarui "
                f"({file_age_seconds:.0f} detik yang lalu). "
                f"Pastikan find_satellites.py berjalan."
            )
        }
    # ─────────────────────────────────────────────────────────────────────────

    try:
        with open(EPHEMERIS_FILE, "r") as f:
            data = json.load(f)
        return data
    except Exception as e:
        return {"status": "error", "message": f"Gagal membaca file: {str(e)}"}


@app.get("/")
def read_root():
    return {"status": "online", "message": "Starlink API Server is running!"}


@app.get("/api/state")
def get_controller_state():
    """
    Mengembalikan kondisi aktual dari controller Mininet.

    QA1: Path absolut — tidak bergantung pada working directory uvicorn.
    TTL check — jika file lebih tua dari CONTROLLER_STATE_TTL_SECONDS,
    kembalikan status 'offline' meskipun file masih ada di disk.
    Ini mencegah HTML menampilkan data stale setelah controller.py
    dan topo.py dimatikan.
    """
    # QA1: gunakan CONTROLLER_STATE (path absolut)
    if not os.path.exists(CONTROLLER_STATE):
        return {"status": "offline", "message": "Controller belum menulis state"}

    # ── TTL CHECK ─────────────────────────────────────────────────────────────
    # Controller menulis atomic setiap ~1 detik. Jika sudah > 5 detik
    # tidak diperbarui → controller pasti sudah mati.
    file_age_seconds = time.time() - os.path.getmtime(CONTROLLER_STATE)
    if file_age_seconds > CONTROLLER_STATE_TTL_SECONDS:
        return {
            "status": "offline",
            "message": (
                f"Controller tidak aktif "
                f"(data terakhir {file_age_seconds:.0f} detik yang lalu)"
            )
        }
    # ─────────────────────────────────────────────────────────────────────────

    try:
        with open(CONTROLLER_STATE, "r") as f:
            data = json.load(f)

        # Pastikan field 'status' selalu ada agar HTML bisa membedakannya.
        if "status" not in data:
            data["status"] = "online"

        if os.path.exists(EPHEMERIS_FILE):
            sat_mtime  = os.path.getmtime(EPHEMERIS_FILE)
            ctrl_mtime = os.path.getmtime(CONTROLLER_STATE)
            if ctrl_mtime < sat_mtime - 2.0:
                data["state_stale"] = True

        return data

    except Exception as e:
        return {"status": "error", "message": str(e)}